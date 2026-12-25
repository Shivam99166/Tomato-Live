from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import Role, get_current_actor, require_roles
from app.db.session import get_db
from app.schemas.phase2 import CreateOrderRequest, OrderResponse, UpdateOrderStatusRequest
from app.services.order_service import (
    create_order_idempotent,
    get_order_for_actor,
    transition_order_status,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("", response_model=OrderResponse)
def create_order(
    payload: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: dict = Depends(require_roles(Role.CUSTOMER, Role.ADMIN)),
    db: Session = Depends(get_db),
) -> OrderResponse:
    if not idempotency_key:
        raise AppError("MISSING_IDEMPOTENCY_KEY", "Idempotency-Key header is required", status_code=400)
    order = create_order_idempotent(
        db=db,
        customer_id=actor["id"],
        restaurant_id=payload.restaurant_id,
        total=payload.total,
        idempotency_key=idempotency_key,
    )
    return OrderResponse.model_validate(order)


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: str,
    actor: dict = Depends(get_current_actor),
    db: Session = Depends(get_db),
) -> OrderResponse:
    order = get_order_for_actor(db=db, order_id=order_id, actor=actor)
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/status", response_model=OrderResponse)
def update_order_status(
    order_id: str,
    payload: UpdateOrderStatusRequest,
    actor: dict = Depends(get_current_actor),
    db: Session = Depends(get_db),
) -> OrderResponse:
    order = transition_order_status(
        db=db,
        order_id=order_id,
        target_status=payload.status,
        actor=actor,
    )
    return OrderResponse.model_validate(order)
