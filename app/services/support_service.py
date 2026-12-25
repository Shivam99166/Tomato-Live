from datetime import datetime, timezone
import json

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.db.models import DispatchOffer, OfferStatus, Order, OrderStatus, Restaurant, Rider
from app.services.order_service import get_order_for_actor
from app.services.sse_service import estimate_eta_minutes

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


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


def _deterministic_fallback(order_id: str, telemetry: dict, delay_class: str) -> str:
    status = telemetry["status"]
    eta = telemetry["eta_minutes"]
    if status == OrderStatus.DELIVERED.value:
        return f"Order {order_id} has been DELIVERED."
    if status == OrderStatus.CANCELLED.value:
        return f"Order {order_id} was CANCELLED."
    if delay_class == "PREP_DELAY":
        return (
            f"Order {order_id} is currently {status} (age: {telemetry['age_minutes']}m). "
            f"There is a restaurant preparation delay. Estimated ETA: {eta} minutes."
        )
    if delay_class == "DISPATCH_DELAY":
        return (
            f"Order {order_id} is READY and awaiting rider assignment "
            f"(pending offers: {telemetry['pending_offers']}). Estimated ETA: {eta} minutes."
        )
    if delay_class == "TRANSIT_DELAY":
        return (
            f"Order {order_id} is PICKED_UP by rider {telemetry['rider_id']} and experiencing transit delay. "
            f"Estimated ETA: {eta} minutes."
        )
    rider_note = f"Rider {telemetry['rider_id']} assigned." if telemetry["rider_assigned"] else "No rider assigned yet."
    return f"Order {order_id} is {status} ({delay_class}). {rider_note} Estimated ETA: {eta} minutes."


def _call_groq_with_tools(
    db: Session,
    order_id: str,
    question: str,
    actor: dict,
) -> tuple[str, dict, str]:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_order_telemetry",
                "description": "Fetch live order status, rider location, ETA, and delay classification for an order.",
                "parameters": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                },
            },
        }
    ]
    messages = [
        {
            "role": "system",
            "content": (
                "You are Tomato Live support. Always call get_order_telemetry with the order_id "
                "before answering. Never invent status, location, ETA, or delay reasons."
            ),
        },
        {"role": "user", "content": f"Order ID: {order_id}\nQuestion: {question}"},
    ]
    headers = {
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
        "Content-Type": "application/json",
    }

    res1 = httpx.post(
        GROQ_CHAT_URL,
        headers=headers,
        json={
            "model": settings.LLM_MODEL,
            "messages": messages,
            "tools": tools,
            "tool_choice": {"type": "function", "function": {"name": "get_order_telemetry"}},
            "temperature": 0.0,
        },
        timeout=15.0,
    )
    res1.raise_for_status()
    msg1 = res1.json()["choices"][0]["message"]
    tool_calls = msg1.get("tool_calls") or []
    if not tool_calls:
        raise ValueError("LLM did not invoke get_order_telemetry tool")

    telemetry = tool_get_order_telemetry(db=db, order_id=order_id, actor=actor)
    delay_class = classify_delay(telemetry)
    tool_payload = {**telemetry, "delay_classification": delay_class}

    messages.append(msg1)
    messages.append(
        {
            "role": "tool",
            "tool_call_id": tool_calls[0]["id"],
            "name": "get_order_telemetry",
            "content": json.dumps(tool_payload),
        }
    )

    res2 = httpx.post(
        GROQ_CHAT_URL,
        headers=headers,
        json={"model": settings.LLM_MODEL, "messages": messages, "temperature": 0.0},
        timeout=15.0,
    )
    res2.raise_for_status()
    answer = res2.json()["choices"][0]["message"]["content"]
    return answer, telemetry, delay_class


def answer_support_query(db: Session, order_id: str, question: str, actor: dict) -> dict:
    if not order_id:
        raise AppError("MISSING_ORDER_ID", "order_id is required", status_code=400)

    # Always authorize & fetch real telemetry first
    telemetry = tool_get_order_telemetry(db=db, order_id=order_id, actor=actor)
    delay_class = classify_delay(telemetry)
    mode = "deterministic_fallback"

    if settings.LLM_API_KEY and settings.LLM_MODEL:
        try:
            answer, telemetry, delay_class = _call_groq_with_tools(db, order_id, question, actor)
            mode = "llm_tool_call"
        except Exception:
            answer = _deterministic_fallback(order_id, telemetry, delay_class)
            mode = "deterministic_fallback"
    else:
        answer = _deterministic_fallback(order_id, telemetry, delay_class)

    return {
        "order_id": order_id,
        "question": question,
        "delay_classification": delay_class,
        "answer": answer,
        "mode": mode,
        "tool_data": telemetry,
    }
