from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.models import DispatchOffer, OfferStatus, Order, Rider
from app.db.session import SessionLocal, get_redis
from app.main import app
from app.services.dispatch_service import accept_offer_atomic, dispatch_order_once, expire_and_requeue_stale_offers

client = TestClient(app)


def _sign_webhook(body_bytes: bytes) -> str:
    t = str(int(time.time()))
    sig = hmac.new(
        settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8"),
        f"{t}.".encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"t={t},v1={sig}"


def test_phase3_location_dispatch_expiry_and_capacity(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)

    actors = client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 1,
        },
    ).json()

    r1, r2 = actors["riders"][0], actors["riders"][1]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    # Rider 1 pings location; Rider 2 does not (offline)
    loc_res = client.post(
        f"/api/riders/{r1['id']}/location",
        headers={"Authorization": f"Bearer {r1['token']}"},
        json={"lat": 12.9716, "lng": 77.5946},
    )
    assert loc_res.status_code == 200

    # Create, pay, accept, and mark READY
    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"idem-{uuid.uuid4()}"},
        json={"restaurant_id": rest["id"], "total": 199.0},
    ).json()
    body = json.dumps(
        {"id": f"evt-{uuid.uuid4()}", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 199.0}}
    ).encode("utf-8")
    assert client.post(
        "/api/payments/webhook",
        headers={"X-Signature": _sign_webhook(body), "Content-Type": "application/json"},
        content=body,
    ).status_code == 200
    assert client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 200
    assert client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    ).status_code == 200

    r = get_redis()
    r.rpop("dispatch:ready_orders")

    # Dispatch offers to Rider 1; duplicate call returns same offer
    with SessionLocal() as db:
        offer1 = dispatch_order_once(db, r, order["id"])
        assert offer1 is not None
        assert offer1.rider_id == r1["id"]
        offer1_dup = dispatch_order_once(db, r, order["id"])
        assert offer1_dup is not None
        assert offer1_dup.id == offer1.id

        # Expire offer1 and bring Rider 2 online -> retries to Rider 2
        db_offer = db.query(DispatchOffer).filter(DispatchOffer.id == offer1.id).first()
        db_offer.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert expire_and_requeue_stale_offers(db, r) >= 1

    r.rpop("dispatch:ready_orders")
    assert client.post(
        f"/api/riders/{r2['id']}/location",
        headers={"Authorization": f"Bearer {r2['token']}"},
        json={"lat": 12.9720, "lng": 77.5950},
    ).status_code == 200

    with SessionLocal() as db:
        offer2 = dispatch_order_once(db, r, order["id"])
        assert offer2 is not None
        assert offer2.rider_id == r2["id"]

    # GET /api/riders/:id/offers
    offers_list = client.get(
        f"/api/riders/{r2['id']}/offers",
        headers={"Authorization": f"Bearer {r2['token']}"},
    )
    assert offers_list.status_code == 200
    assert len(offers_list.json()["offers"]) == 1

    # Simultaneous accept: first succeeds, second fails with 409
    def _accept():
        return client.post(
            f"/api/riders/{r2['id']}/offers/{offer2.id}/accept",
            headers={"Authorization": f"Bearer {r2['token']}"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        res_a, res_b = list(pool.map(lambda _: _accept(), range(2)))
    codes = sorted([res_a.status_code, res_b.status_code])
    assert codes == [200, 409]

    # Deliver order -> releases rider capacity
    assert client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {r2['token']}"},
        json={"status": "PICKED_UP"},
    ).status_code == 200
    assert client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {r2['token']}"},
        json={"status": "DELIVERED"},
    ).status_code == 200

    with SessionLocal() as db:
        rider2 = db.query(Rider).filter(Rider.id == r2["id"]).first()
        assert rider2.active_orders_count == 0


def test_phase3_concurrency_100_riders_300_orders(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", True)
    t0 = time.monotonic()

    actors = client.post(
        "/api/eval/actors",
        json={
            "riders": 100,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 3,
        },
    ).json()
    riders = actors["riders"]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    r = get_redis()
    r.delete("riders:geo")
    pipe = r.pipeline()
    for idx, rd in enumerate(riders):
        pipe.geoadd("riders:geo", (77.5946 + idx * 0.0001, 12.9716, rd["id"]))
        pipe.setex(f"rider:alive:{rd['id']}", 60, "1")
    pipe.execute()

    # Create 300 paid READY orders directly in DB for fast concurrency stress
    order_ids: list[str] = []
    with SessionLocal() as db:
        for i in range(300):
            oid = str(uuid.uuid4())
            db.add(
                Order(
                    id=oid,
                    customer_id=cust["id"],
                    restaurant_id=rest["id"],
                    status="READY",
                    total=100.0,
                    is_paid=True,
                    idempotency_key=f"stress-{oid}",
                )
            )
            order_ids.append(oid)
        db.commit()

    # Dispatch & accept concurrently (with retry if a rider hits capacity mid-flight)
    def _dispatch_and_accept(oid: str) -> bool:
        from app.core.errors import AppError
        from app.core.security import Role

        for _ in range(25):
            with SessionLocal() as db:
                offer = dispatch_order_once(db, get_redis(), oid, radius_km=50.0)
                if offer is None:
                    return False
                try:
                    accept_offer_atomic(db, offer.rider_id, offer.id, {"id": "admin", "role": Role.ADMIN})
                    return True
                except AppError as exc:
                    if exc.code == "RIDER_AT_CAPACITY":
                        db_offer = db.query(DispatchOffer).filter(DispatchOffer.id == offer.id).first()
                        if db_offer:
                            db_offer.status = OfferStatus.EXPIRED
                            db.commit()
                        continue
                    raise
        return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(_dispatch_and_accept, order_ids))

    elapsed = time.monotonic() - t0
    assert elapsed < 120.0
    assert all(results)

    with SessionLocal() as db:
        assigned_orders = db.query(Order).filter(Order.id.in_(order_ids)).all()
        assert all(o.rider_id is not None for o in assigned_orders)
        rider_ids = [rd["id"] for rd in riders]
        db_riders = db.query(Rider).filter(Rider.id.in_(rider_ids)).all()
        assert all(rd.active_orders_count <= rd.capacity for rd in db_riders)
        assert sum(rd.active_orders_count for rd in db_riders) == 300
