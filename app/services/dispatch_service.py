from datetime import datetime, timedelta, timezone

from redis import Redis
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import Role
from app.db.models import DispatchOffer, OfferStatus, Order, OrderStatus, Restaurant, Rider
from app.services.location_service import find_nearest_online_riders
from app.services.order_service import DISPATCH_QUEUE_KEY

OFFER_TTL_SECONDS = 30


def dispatch_order_once(
    db: Session,
    r: Redis,
    order_id: str,
    radius_km: float = 10.0,
) -> DispatchOffer | None:
    order = db.query(Order).filter(Order.id == order_id).with_for_update().first()
    if order is None or order.status != OrderStatus.READY or not order.is_paid or order.rider_id is not None:
        db.rollback()
        return None

    now = datetime.now(timezone.utc)
    existing_offers = db.query(DispatchOffer).filter(DispatchOffer.order_id == order.id).all()
    tried_rider_ids: set[str] = set()
    for offer in existing_offers:
        if offer.status == OfferStatus.PENDING:
            if offer.expires_at > now:
                db.rollback()
                return offer
            offer.status = OfferStatus.EXPIRED
        tried_rider_ids.add(offer.rider_id)

    restaurant = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    if restaurant is None:
        db.commit()
        return None

    candidates = find_nearest_online_riders(r, restaurant.lat, restaurant.lng, radius_km=radius_km)
    eligible_ids = [rid for rid in candidates if rid not in tried_rider_ids]
    if eligible_ids:
        riders_by_id = {
            rd.id: rd
            for rd in db.query(Rider).filter(Rider.id.in_(eligible_ids)).all()
        }
        for rider_id in eligible_ids:
            rider = riders_by_id.get(rider_id)
            if rider is not None and rider.active_orders_count < rider.capacity:
                new_offer = DispatchOffer(
                    order_id=order.id,
                    rider_id=rider.id,
                    status=OfferStatus.PENDING,
                    expires_at=now + timedelta(seconds=OFFER_TTL_SECONDS),
                )
                db.add(new_offer)
                db.commit()
                db.refresh(new_offer)
                return new_offer

    db.commit()
    return None


def expire_and_requeue_stale_offers(db: Session, r: Redis) -> int:
    now = datetime.now(timezone.utc)
    stale = (
        db.query(DispatchOffer)
        .filter(DispatchOffer.status == OfferStatus.PENDING, DispatchOffer.expires_at <= now)
        .all()
    )
    requeued_orders: set[str] = set()
    for offer in stale:
        offer.status = OfferStatus.EXPIRED
        requeued_orders.add(offer.order_id)
    if stale:
        db.commit()

    # Recover READY paid unassigned orders with no active PENDING offer
    if r.llen(DISPATCH_QUEUE_KEY) < 1000:
        unassigned_ready = (
            db.query(Order)
            .filter(Order.status == OrderStatus.READY, Order.is_paid.is_(True), Order.rider_id.is_(None))
            .limit(50)
            .all()
        )
        for order in unassigned_ready:
            has_active_offer = (
                db.query(DispatchOffer)
                .filter(
                    DispatchOffer.order_id == order.id,
                    DispatchOffer.status == OfferStatus.PENDING,
                    DispatchOffer.expires_at > now,
                )
                .first()
            )
            if has_active_offer is None:
                requeued_orders.add(order.id)

    for oid in requeued_orders:
        r.lpush(DISPATCH_QUEUE_KEY, oid)
    return len(stale)


def get_rider_offers(db: Session, rider_id: str, actor: dict) -> list[dict]:
    rider = db.query(Rider).filter(Rider.id == rider_id).first()
    if rider is None:
        raise AppError("RIDER_NOT_FOUND", "Rider not found", status_code=404)
    if actor["role"] != Role.ADMIN and rider.user_id != actor["id"]:
        raise AppError("FORBIDDEN", "Not authorized to view this rider's offers", status_code=403)

    now = datetime.now(timezone.utc)
    offers = (
        db.query(DispatchOffer)
        .filter(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > now,
        )
        .order_by(DispatchOffer.created_at.asc())
        .all()
    )
    return [{"offer_id": o.id, "order_id": o.order_id} for o in offers]


def accept_offer_atomic(
    db: Session,
    rider_id: str,
    offer_id: str,
    actor: dict,
) -> dict:
    offer = db.query(DispatchOffer).filter(DispatchOffer.id == offer_id).with_for_update().first()
    if offer is None or offer.rider_id != rider_id:
        raise AppError("OFFER_NOT_FOUND", "Offer not found for this rider", status_code=404)

    rider = db.query(Rider).filter(Rider.id == rider_id).with_for_update().first()
    if rider is None:
        raise AppError("RIDER_NOT_FOUND", "Rider not found", status_code=404)
    if actor["role"] != Role.ADMIN and rider.user_id != actor["id"]:
        raise AppError("FORBIDDEN", "Not authorized to accept this offer", status_code=403)

    now = datetime.now(timezone.utc)
    if offer.status != OfferStatus.PENDING or offer.expires_at <= now:
        if offer.status == OfferStatus.PENDING and offer.expires_at <= now:
            offer.status = OfferStatus.EXPIRED
            db.commit()
            from app.db.session import get_redis

            get_redis().lpush(DISPATCH_QUEUE_KEY, offer.order_id)
        raise AppError("OFFER_EXPIRED", "Offer is no longer valid or has expired", status_code=409)

    order = db.query(Order).filter(Order.id == offer.order_id).with_for_update().first()
    if order is None or order.status != OrderStatus.READY or not order.is_paid:
        raise AppError("ORDER_NOT_DISPATCHABLE", "Order is not READY and paid", status_code=409)
    if order.rider_id is not None:
        raise AppError("ORDER_ALREADY_ASSIGNED", "Order already assigned to a rider", status_code=409)
    if rider.active_orders_count >= rider.capacity:
        raise AppError("RIDER_AT_CAPACITY", "Rider has reached maximum capacity", status_code=409)

    offer.status = OfferStatus.ACCEPTED
    order.rider_id = rider.id
    rider.active_orders_count += 1

    db.query(DispatchOffer).filter(
        DispatchOffer.order_id == order.id,
        DispatchOffer.id != offer.id,
        DispatchOffer.status == OfferStatus.PENDING,
    ).update({"status": OfferStatus.EXPIRED}, synchronize_session=False)

    db.commit()
    db.refresh(order)

    import json
    from app.db.session import get_redis
    from app.services.sse_service import build_tracking_snapshot

    snapshot = build_tracking_snapshot(db, order)
    get_redis().publish(f"order:{order.id}:track", json.dumps(snapshot))

    return {
        "offer_id": offer.id,
        "order_id": order.id,
        "rider_id": rider.id,
        "status": "ACCEPTED",
    }
