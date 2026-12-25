import asyncio
import json
import math
from typing import AsyncGenerator

from fastapi import Request
from sqlalchemy.orm import Session

from app.db.models import Order, OrderStatus, Restaurant, Rider
from app.db.session import SessionLocal, get_redis


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r_earth = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return 2 * r_earth * math.asin(math.sqrt(a))


def estimate_eta_minutes(
    status: OrderStatus,
    rider_lat: float | None,
    rider_lng: float | None,
    rest_lat: float,
    rest_lng: float,
) -> int | None:
    if status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        return 0
    if rider_lat is None or rider_lng is None:
        return 20 if status in (OrderStatus.PLACED, OrderStatus.ACCEPTED) else 15
    dist_km = haversine_km(rider_lat, rider_lng, rest_lat, rest_lng)
    travel_mins = math.ceil((dist_km / 25.0) * 60)
    buffer_mins = 5 if status == OrderStatus.READY else 2
    return max(1, travel_mins + buffer_mins)


def build_tracking_snapshot(db: Session, order: Order) -> dict:
    rest = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    rider = db.query(Rider).filter(Rider.id == order.rider_id).first() if order.rider_id else None
    eta = estimate_eta_minutes(
        order.status,
        rider.lat if rider else None,
        rider.lng if rider else None,
        rest.lat if rest else 0.0,
        rest.lng if rest else 0.0,
    )
    return {
        "order_id": order.id,
        "status": order.status.value,
        "rider_id": order.rider_id,
        "rider_lat": rider.lat if rider else None,
        "rider_lng": rider.lng if rider else None,
        "eta_minutes": eta,
        "eta_note": "estimate_without_destination" if order.status == OrderStatus.PICKED_UP else "to_pickup_or_prep",
    }


async def stream_order_tracking(request: Request, order_id: str) -> AsyncGenerator[str, None]:
    with SessionLocal() as db:
        order = db.query(Order).filter(Order.id == order_id).first()
        if order is None:
            yield f"event: error\ndata: {json.dumps({'error': 'ORDER_NOT_FOUND'})}\n\n"
            return
        snapshot = build_tracking_snapshot(db, order)
        yield f"data: {json.dumps(snapshot)}\n\n"
        if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
            return

    r = get_redis()
    pubsub = r.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(f"order:{order_id}:track")
    try:
        while True:
            if await request.is_disconnected():
                break
            msg = await asyncio.to_thread(pubsub.get_message, timeout=1.0)
            if msg and msg.get("type") == "message":
                yield f"data: {msg['data']}\n\n"
                try:
                    data = json.loads(msg["data"])
                    if data.get("status") in (OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value):
                        break
                except Exception:
                    pass
            await asyncio.sleep(0.2)
    finally:
        pubsub.close()
