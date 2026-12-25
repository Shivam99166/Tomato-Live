from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import Role, require_roles
from app.db.session import get_db
from app.schemas.phase3 import AcceptOfferResponse, LocationPingRequest, RiderOffersResponse
from app.services.dispatch_service import accept_offer_atomic, get_rider_offers
from app.services.location_service import update_rider_location

router = APIRouter(prefix="/api/riders", tags=["riders"])


@router.post("/{rider_id}/location")
def post_rider_location(
    rider_id: str,
    payload: LocationPingRequest,
    actor: dict = Depends(require_roles(Role.RIDER, Role.ADMIN)),
    db: Session = Depends(get_db),
) -> dict:
    return update_rider_location(db=db, rider_id=rider_id, lat=payload.lat, lng=payload.lng, actor=actor)


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
def list_rider_offers(
    rider_id: str,
    actor: dict = Depends(require_roles(Role.RIDER, Role.ADMIN)),
    db: Session = Depends(get_db),
) -> RiderOffersResponse:
    offers = get_rider_offers(db=db, rider_id=rider_id, actor=actor)
    return RiderOffersResponse(offers=offers)


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=AcceptOfferResponse)
def accept_rider_offer(
    rider_id: str,
    offer_id: str,
    actor: dict = Depends(require_roles(Role.RIDER, Role.ADMIN)),
    db: Session = Depends(get_db),
) -> AcceptOfferResponse:
    result = accept_offer_atomic(db=db, rider_id=rider_id, offer_id=offer_id, actor=actor)
    return AcceptOfferResponse(**result)
