from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import DispatchOffer, OfferStatus, Order, OrderStatus, Restaurant, Rider
from app.services.order_service import get_order_for_actor
from app.services.sse_service import estimate_eta_minutes


def tool_get_order_telemetry(db: Session, order_id: str, actor: dict) -> dict:
    order = get_order_for_actor(db=db, order_id=order_id, actor=actor)
    rest = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    rider = db.query(Rider).filter(Rider.id == order.rider_id).first() if order.rider_id else None
    pending_offers = (
        db.query(DispatchOffer)
        .filter(DispatchOffer.order_id == order.id, DispatchOffer.status == OfferStatus.PENDING)
        .count()
    )

    now = datetime.now(timezone.utc)
    age_minutes = max(0, int((now - order.created_at).total_seconds() // 60))
    eta_minutes = estimate_eta_minutes(
        order.status,
        rider.lat if rider else None,
        rider.lng if rider else None,
        rest.lat if rest else 0.0,
        rest.lng if rest else 0.0,
    )

    return {
        "order_id": order.id,
        "status": order.status.value,
        "is_paid": order.is_paid,
        "rider_assigned": order.rider_id is not None,
        "rider_id": order.rider_id,
        "rider_lat": rider.lat if rider else None,
        "rider_lng": rider.lng if rider else None,
        "pending_offers": pending_offers,
        "age_minutes": age_minutes,
        "eta_minutes": eta_minutes,
    }


def classify_delay(telemetry: dict) -> str:
    status = telemetry["status"]
    age = telemetry["age_minutes"]
    if status == OrderStatus.DELIVERED.value:
        return "DELIVERED"
    if status == OrderStatus.CANCELLED.value:
        return "CANCELLED"
    if status in (OrderStatus.PLACED.value, OrderStatus.ACCEPTED.value) and age > 15:
        return "PREP_DELAY"
    if status == OrderStatus.READY.value and not telemetry["rider_assigned"] and age > 5:
        return "DISPATCH_DELAY"
    if status == OrderStatus.PICKED_UP.value and age > 30:
        return "TRANSIT_DELAY"
    return "ON_TIME"


def answer_support_query(db: Session, order_id: str, question: str, actor: dict) -> dict:
    if not order_id:
        raise AppError("MISSING_ORDER_ID", "order_id is required", status_code=400)

    telemetry = tool_get_order_telemetry(db=db, order_id=order_id, actor=actor)
    delay_class = classify_delay(telemetry)
    status = telemetry["status"]
    eta = telemetry["eta_minutes"]

    if status == OrderStatus.DELIVERED.value:
        answer = f"Order {order_id} has been DELIVERED."
    elif status == OrderStatus.CANCELLED.value:
        answer = f"Order {order_id} was CANCELLED."
    elif delay_class == "PREP_DELAY":
        answer = (
            f"Order {order_id} is currently {status} (age: {telemetry['age_minutes']}m). "
            f"There is a restaurant preparation delay. Estimated ETA: {eta} minutes."
        )
    elif delay_class == "DISPATCH_DELAY":
        answer = (
            f"Order {order_id} is READY and awaiting rider assignment "
            f"(pending offers: {telemetry['pending_offers']}). Estimated ETA: {eta} minutes."
        )
    elif delay_class == "TRANSIT_DELAY":
        answer = (
            f"Order {order_id} is PICKED_UP by rider {telemetry['rider_id']} and experiencing transit delay. "
            f"Estimated ETA: {eta} minutes."
        )
    else:
        rider_note = f"Rider {telemetry['rider_id']} assigned." if telemetry["rider_assigned"] else "No rider assigned yet."
        answer = f"Order {order_id} is {status} ({delay_class}). {rider_note} Estimated ETA: {eta} minutes."

    return {
        "order_id": order_id,
        "question": question,
        "delay_classification": delay_class,
        "answer": answer,
        "tool_data": telemetry,
    }
