from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import get_current_actor
from app.db.session import get_db
from app.services.support_service import answer_support_query

router = APIRouter(prefix="/api/support", tags=["support"])


class SupportAskRequest(BaseModel):
    order_id: str
    question: str = Field(min_length=1, max_length=500)


@router.post("/ask")
def ask_support(
    payload: SupportAskRequest,
    actor: dict = Depends(get_current_actor),
    db: Session = Depends(get_db),
) -> dict:
    return answer_support_query(
        db=db,
        order_id=payload.order_id,
        question=payload.question,
        actor=actor,
    )
