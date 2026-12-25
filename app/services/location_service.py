from datetime import datetime, timezone
import json

from redis import Redis
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import Role
from app.db.models import Order, OrderStatus, Rider
from app.db.session import get_redis

RIDERS_GEO_KEY = "riders:geo"
RIDER_ALIVE_PREFIX = "rider:alive:"
RIDER_TTL_SECONDS = 60


def update_rider_location(
    db: Session,
    rider_id: str,
    lat: float,
    lng: float,
    actor: dict,
) -> dict:
    rider = db.query(Rider).filter(Rider.id == rider_id).first()
    if rider is None:
        raise AppError("RIDER_NOT_FOUND", "Rider not found", status_code=404)

    if actor["role"] != Role.ADMIN and rider.user_id != actor["id"]:
        raise AppError("FORBIDDEN", "Not authorized to update this rider's location", status_code=403)

    now = datetime.now(timezone.utc)
    rider.lat = lat
    rider.lng = lng
    rider.last_ping_at = now
    db.commit()

    r = get_redis()
    r.geoadd(RIDERS_GEO_KEY, (lng, lat, rider.id))
    r.setex(f"{RIDER_ALIVE_PREFIX}{rider.id}", RIDER_TTL_SECONDS, "1")

    active_orders = (
        db.query(Order)
        .filter(
            Order.rider_id == rider.id,
            Order.status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]),
        )
        .all()
    )
    for order in active_orders:
        r.publish(
            f"order:{order.id}:track",
            json.dumps(
                {
                    "order_id": order.id,
                    "status": order.status.value,
                    "rider_lat": lat,
                    "rider_lng": lng,
                    "updated_at": now.isoformat(),
                }
            ),
        )

    return {"rider_id": rider.id, "lat": lat, "lng": lng, "last_ping_at": now.isoformat()}


def find_nearest_online_riders(
    r: Redis,
    lat: float,
    lng: float,
    radius_km: float = 10.0,
) -> list[str]:
    candidates = r.geosearch(
        RIDERS_GEO_KEY,
        longitude=lng,
        latitude=lat,
        radius=radius_km,
        unit="km",
        sort="ASC",
    )
    if not candidates:
        return []
    pipe = r.pipeline()
    for cid in candidates:
        pipe.exists(f"{RIDER_ALIVE_PREFIX}{cid}")
    alive_flags = pipe.execute()
    return [cid for cid, alive in zip(candidates, alive_flags) if alive]
