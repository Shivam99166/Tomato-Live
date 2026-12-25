from pydantic import BaseModel, Field

from app.db.models import OrderStatus


class LatLng(BaseModel):
    lat: float
    lng: float


class EvalActorsRequest(BaseModel):
    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=100)
    customers: int = Field(ge=0, le=500)
    near: LatLng
    rider_capacity: int = Field(default=2, ge=1, le=10)


class CreateOrderRequest(BaseModel):
    restaurant_id: str
    total: float = Field(gt=0)


class UpdateOrderStatusRequest(BaseModel):
    status: OrderStatus


class OrderResponse(BaseModel):
    id: str
    customer_id: str
    restaurant_id: str
    rider_id: str | None
    status: OrderStatus
    total: float
    is_paid: bool

    model_config = {"from_attributes": True}
