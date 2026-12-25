from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import Role
from app.db.models import Order, OrderStatus, Restaurant, Rider
from app.db.session import get_redis

DISPATCH_QUEUE_KEY = "dispatch:ready_orders"

LEGAL_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PLACED: {OrderStatus.ACCEPTED, OrderStatus.CANCELLED},
    OrderStatus.ACCEPTED: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.PICKED_UP, OrderStatus.CANCELLED},
    OrderStatus.PICKED_UP: {OrderStatus.DELIVERED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}


def create_order_idempotent(
    db: Session,
    customer_id: str,
    restaurant_id: str,
    total: float,
    idempotency_key: str,
) -> Order:
    existing = db.query(Order).filter(Order.idempotency_key == idempotency_key).first()
    if existing is not None:
        return existing

    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if restaurant is None:
        raise AppError("RESTAURANT_NOT_FOUND", "Restaurant not found", status_code=404)

    order = Order(
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        status=OrderStatus.PLACED,
        total=total,
        is_paid=False,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def get_order_for_actor(db: Session, order_id: str, actor: dict) -> Order:
    order = db.query(Order).filter(Order.id == order_id).first()
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

    role = actor["role"]
    if role == Role.ADMIN:
        return order
    if role == Role.CUSTOMER and order.customer_id == actor["id"]:
        return order
    if role == Role.RESTAURANT:
        rest = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
        if rest and rest.owner_id == actor["id"]:
            return order
    if role == Role.RIDER:
        rider = db.query(Rider).filter(Rider.user_id == actor["id"]).first()
        if rider and order.rider_id == rider.id:
            return order

    raise AppError("FORBIDDEN", "Not authorized to view this order", status_code=403)


def transition_order_status(
    db: Session,
    order_id: str,
    target_status: OrderStatus,
    actor: dict,
) -> Order:
    order = db.query(Order).filter(Order.id == order_id).first()
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

    if target_status not in LEGAL_TRANSITIONS[order.status]:
        raise AppError(
            "ILLEGAL_TRANSITION",
            f"Cannot transition from {order.status.value} to {target_status.value}",
            status_code=400,
        )

    role = actor["role"]
    if target_status == OrderStatus.ACCEPTED:
        if role not in (Role.RESTAURANT, Role.ADMIN):
            raise AppError("FORBIDDEN", "Only restaurant or admin can accept orders", status_code=403)
        if not order.is_paid:
            raise AppError("PAYMENT_REQUIRED", "Order must be paid before acceptance", status_code=402)
    elif target_status == OrderStatus.READY:
        if role not in (Role.RESTAURANT, Role.ADMIN):
            raise AppError("FORBIDDEN", "Only restaurant or admin can mark order READY", status_code=403)
    elif target_status in (OrderStatus.PICKED_UP, OrderStatus.DELIVERED):
        if role not in (Role.RIDER, Role.ADMIN):
            raise AppError("FORBIDDEN", "Only rider or admin can update delivery status", status_code=403)
    elif target_status == OrderStatus.CANCELLED:
        if role == Role.RIDER:
            raise AppError("FORBIDDEN", "Riders cannot cancel orders", status_code=403)
        if role == Role.CUSTOMER and order.status not in (OrderStatus.PLACED, OrderStatus.ACCEPTED):
            raise AppError("FORBIDDEN", "Customer cannot cancel after order is READY", status_code=403)

    order.status = target_status
    if target_status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED) and order.rider_id is not None:
        rider = db.query(Rider).filter(Rider.id == order.rider_id).with_for_update().first()
        if rider is not None and rider.active_orders_count > 0:
            rider.active_orders_count -= 1

    db.commit()
    db.refresh(order)

    if target_status == OrderStatus.READY:
        r = get_redis()
        r.lpush(DISPATCH_QUEUE_KEY, order.id)

    return order
