import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import get_redis
from app.main import app

client = TestClient(app)


def _sign_webhook(body_bytes: bytes, ts: int | None = None) -> str:
    t = str(ts or int(time.time()))
    sig = hmac.new(
        settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8"),
        f"{t}.".encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"t={t},v1={sig}"


def test_phase2_order_payment_and_state_machine(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)

    actors_res = client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert actors_res.status_code == 200
    actors = actors_res.json()
    rest_id = actors["restaurants"][0]["id"]
    rest_token = actors["restaurants"][0]["token"]
    cust_token = actors["customers"][0]["token"]

    idem_key = f"idem-{uuid.uuid4()}"
    order_res1 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": idem_key},
        json={"restaurant_id": rest_id, "total": 249.50},
    )
    assert order_res1.status_code == 200
    order1 = order_res1.json()
    assert order1["status"] == "PLACED"
    assert order1["total"] == 249.50

    # Idempotent retry returns the exact same order
    order_res2 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": idem_key},
        json={"restaurant_id": rest_id, "total": 249.50},
    )
    assert order_res2.status_code == 200
    assert order_res2.json()["id"] == order1["id"]

    # Cannot accept unpaid order
    accept_unpaid = client.post(
        f"/api/orders/{order1['id']}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    assert accept_unpaid.status_code == 402

    # Invalid webhook signature rejected
    event_id = f"evt-{uuid.uuid4()}"
    webhook_body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order1["id"], "amount": 249.50},
        }
    ).encode("utf-8")
    bad_sig = client.post(
        "/api/payments/webhook",
        headers={"X-Signature": "t=123,v1=deadbeef", "Content-Type": "application/json"},
        content=webhook_body,
    )
    assert bad_sig.status_code == 401

    # Valid webhook marks order paid
    good_sig = _sign_webhook(webhook_body)
    pay_res = client.post(
        "/api/payments/webhook",
        headers={"X-Signature": good_sig, "Content-Type": "application/json"},
        content=webhook_body,
    )
    assert pay_res.status_code == 200
    assert pay_res.json()["status"] == "processed"

    # Duplicate webhook event is idempotent
    dup_res = client.post(
        "/api/payments/webhook",
        headers={"X-Signature": good_sig, "Content-Type": "application/json"},
        content=webhook_body,
    )
    assert dup_res.status_code == 200
    assert dup_res.json()["status"] == "already_processed"

    # Accept & mark READY -> enqueues to Redis
    accept_ok = client.post(
        f"/api/orders/{order1['id']}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    assert accept_ok.status_code == 200
    assert accept_ok.json()["status"] == "ACCEPTED"

    ready_ok = client.post(
        f"/api/orders/{order1['id']}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "READY"},
    )
    assert ready_ok.status_code == 200
    assert ready_ok.json()["status"] == "READY"

    # Clean up test queue item
    r = get_redis()
    assert r.lrem("dispatch:ready_orders", 1, order1["id"]) == 1
