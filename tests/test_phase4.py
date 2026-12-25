import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.models import OrderStatus
from app.main import app
from app.services.sse_service import estimate_eta_minutes, haversine_km
from app.services.support_service import classify_delay

client = TestClient(app)


def test_haversine_and_eta() -> None:
    dist = haversine_km(12.9716, 77.5946, 12.9716, 77.5946)
    assert dist == 0.0
    assert estimate_eta_minutes(OrderStatus.DELIVERED, 12.97, 77.59, 12.97, 77.59) == 0
    assert estimate_eta_minutes(OrderStatus.READY, 12.9716, 77.5946, 12.9816, 77.5946) >= 5


def test_delay_classification() -> None:
    assert classify_delay({"status": "PLACED", "age_minutes": 20, "rider_assigned": False}) == "PREP_DELAY"
    assert classify_delay({"status": "READY", "age_minutes": 10, "rider_assigned": False}) == "DISPATCH_DELAY"
    assert classify_delay({"status": "PICKED_UP", "age_minutes": 35, "rider_assigned": True}) == "TRANSIT_DELAY"
    assert classify_delay({"status": "READY", "age_minutes": 2, "rider_assigned": True}) == "ON_TIME"


def test_support_ask_grounded_in_db(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)
    actors = client.post(
        "/api/eval/actors",
        json={
            "riders": 0,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
        },
    ).json()
    rest_id = actors["restaurants"][0]["id"]
    cust_token = actors["customers"][0]["token"]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": f"idem-{uuid.uuid4()}"},
        json={"restaurant_id": rest_id, "total": 150.0},
    ).json()

    res = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"order_id": order["id"], "question": "Where is my order?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["order_id"] == order["id"]
    assert body["delay_classification"] == "ON_TIME"
    assert body["tool_data"]["status"] == "PLACED"
    assert "PLACED" in body["answer"]
