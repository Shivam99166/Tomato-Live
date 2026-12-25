from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.security import get_current_actor
from app.db.session import get_db
from app.services.order_service import get_order_for_actor
from app.services.sse_service import stream_order_tracking

router = APIRouter(prefix="/api/orders", tags=["tracking"])


@router.get("/{order_id}/track")
async def track_order(
    order_id: str,
    request: Request,
    actor: dict = Depends(get_current_actor),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    get_order_for_actor(db=db, order_id=order_id, actor=actor)
    return StreamingResponse(
        stream_order_tracking(request, order_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
