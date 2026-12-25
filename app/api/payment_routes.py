import json
import time

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import verify_hmac_signature
from app.db.models import Order, PaymentEvent
from app.db.session import get_db

router = APIRouter(prefix="/api/payments", tags=["payments"])

REPLAY_WINDOW_SECONDS = 300


def _parse_signature_header(sig_header: str | None) -> tuple[str, str]:
    if not sig_header:
        raise AppError("MISSING_SIGNATURE", "Missing X-Signature header", status_code=401)
    parts = {}
    for item in sig_header.split(","):
        if "=" in item:
            k, v = item.strip().split("=", 1)
            parts[k] = v
    if "t" not in parts or "v1" not in parts:
        raise AppError("INVALID_SIGNATURE_FORMAT", "Malformed X-Signature header", status_code=401)
    return parts["t"], parts["v1"]


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: Session = Depends(get_db),
) -> dict:
    raw_body = await request.body()
    ts_str, v1 = _parse_signature_header(x_signature)

    try:
        ts_int = int(ts_str)
    except ValueError as exc:
        raise AppError("INVALID_TIMESTAMP", "Invalid signature timestamp", status_code=401) from exc

    if abs(int(time.time()) - ts_int) > REPLAY_WINDOW_SECONDS:
        raise AppError("STALE_WEBHOOK", "Webhook timestamp outside replay window", status_code=401)

    if not verify_hmac_signature(settings.PAYMENT_WEBHOOK_SECRET, ts_str, raw_body, v1):
        raise AppError("INVALID_SIGNATURE", "Webhook signature verification failed", status_code=401)

    payload = json.loads(raw_body.decode("utf-8"))
    event_id = payload.get("id")
    event_type = payload.get("type")
    data = payload.get("data") or {}
    order_id = data.get("order_id")
    amount = data.get("amount")

    if not event_id or not order_id or amount is None:
        raise AppError("INVALID_WEBHOOK_PAYLOAD", "Missing required payment fields", status_code=400)

    existing = db.query(PaymentEvent).filter(PaymentEvent.event_id == event_id).first()
    if existing is not None:
        return {"status": "already_processed", "event_id": event_id}

    order = db.query(Order).filter(Order.id == order_id).first()
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "Order not found", status_code=404)

    if event_type == "payment.succeeded":
        order.is_paid = True

    db.add(PaymentEvent(event_id=event_id, order_id=order_id, amount=amount))
    db.commit()
    return {"status": "processed", "event_id": event_id, "order_id": order_id}
