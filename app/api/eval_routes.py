from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import Role, create_access_token
from app.db.models import Restaurant, Rider, User
from app.db.session import get_db
from app.schemas.phase2 import EvalActorsRequest

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/actors")
def create_eval_actors(payload: EvalActorsRequest, db: Session = Depends(get_db)) -> dict:
    if not settings.ENABLE_EVAL_HOOKS:
        raise AppError("EVAL_DISABLED", "Eval hooks are disabled", status_code=403)

    riders_out = []
    for i in range(payload.riders):
        user = User(role=Role.RIDER.value, name=f"eval-rider-{i}")
        db.add(user)
        db.flush()
        rider = Rider(
            user_id=user.id,
            capacity=payload.rider_capacity,
            lat=payload.near.lat,
            lng=payload.near.lng,
        )
        db.add(rider)
        db.flush()
        riders_out.append(
            {
                "id": rider.id,
                "token": create_access_token(user.id, Role.RIDER),
                "capacity": rider.capacity,
            }
        )

    restaurants_out = []
    for i in range(payload.restaurants):
        user = User(role=Role.RESTAURANT.value, name=f"eval-restaurant-{i}")
        db.add(user)
        db.flush()
        rest = Restaurant(owner_id=user.id, lat=payload.near.lat, lng=payload.near.lng)
        db.add(rest)
        db.flush()
        restaurants_out.append(
            {
                "id": rest.id,
                "token": create_access_token(user.id, Role.RESTAURANT),
            }
        )

    customers_out = []
    for i in range(payload.customers):
        user = User(role=Role.CUSTOMER.value, name=f"eval-customer-{i}")
        db.add(user)
        db.flush()
        customers_out.append(
            {
                "id": user.id,
                "token": create_access_token(user.id, Role.CUSTOMER),
            }
        )

    db.commit()
    return {
        "riders": riders_out,
        "restaurants": restaurants_out,
        "customers": customers_out,
    }
