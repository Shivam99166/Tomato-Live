import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app

client = TestClient(app)


def _sign(body: bytes) -> str:
    t = str(int(time.time()))
    sig = hmac.new(settings.PAYMENT_WEBHOOK_SECRET.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={sig}"


def test_cross_account_ownership_and_scoped_idempotency(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)
    actors = client.post(
        "/api/eval/actors",
        json={"riders": 1, "restaurants": 2, "customers": 2, "near": {"lat": 12.9716, "lng": 77.5946}},
    ).json()

    r1, r2 = actors["restaurants"][0], actors["restaurants"][1]
    c1, c2 = actors["customers"][0], actors["customers"][1]
    rider1 = actors["riders"][0]

    shared_key = f"shared-{uuid.uuid4()}"
    o1 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {c1['token']}", "Idempotency-Key": shared_key},
        json={"restaurant_id": r1["id"], "total": 100.0},
    ).json()
    o2 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {c2['token']}", "Idempotency-Key": shared_key},
        json={"restaurant_id": r1["id"], "total": 100.0},
    ).json()
    assert o1["id"] != o2["id"]

    # Pay order 1
    body = json.dumps(
        {"id": f"evt-{uuid.uuid4()}", "type": "payment.succeeded", "data": {"order_id": o1["id"], "amount": 100.0}}
    ).encode()
    assert client.post(
        "/api/payments/webhook",
        headers={"X-Signature": _sign(body), "Content-Type": "application/json"},
        content=body,
    ).status_code == 200

    # Restaurant 2 cannot accept Restaurant 1's order
    assert (
        client.post(
            f"/api/orders/{o1['id']}/status",
            headers={"Authorization": f"Bearer {r2['token']}"},
            json={"status": "ACCEPTED"},
        ).status_code
        == 403
    )

    # Customer 2 cannot cancel Customer 1's order
    assert (
        client.post(
            f"/api/orders/{o1['id']}/status",
            headers={"Authorization": f"Bearer {c2['token']}"},
            json={"status": "CANCELLED"},
        ).status_code
        == 403
    )

    # Unassigned rider cannot mark PICKED_UP
    assert (
        client.post(
            f"/api/orders/{o1['id']}/status",
            headers={"Authorization": f"Bearer {rider1['token']}"},
            json={"status": "PICKED_UP"},
        ).status_code
        == 403
    )


def test_sse_initial_snapshot_on_delivered_order(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)
    actors = client.post(
        "/api/eval/actors",
        json={"riders": 0, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}},
    ).json()
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    o = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"sse-{uuid.uuid4()}"},
        json={"restaurant_id": rest["id"], "total": 99.0},
    ).json()
    assert (
        client.post(
            f"/api/orders/{o['id']}/status",
            headers={"Authorization": f"Bearer {cust['token']}"},
            json={"status": "CANCELLED"},
        ).status_code
        == 200
    )

    with client.stream("GET", f"/api/orders/{o['id']}/track", headers={"Authorization": f"Bearer {cust['token']}"}) as res:
        assert res.status_code == 200
        lines = [ln for ln in res.iter_lines() if ln.startswith("data: ")]
        assert len(lines) >= 1
        payload = json.loads(lines[0].removeprefix("data: "))
        assert payload["order_id"] == o["id"]
        assert payload["status"] == "CANCELLED"
