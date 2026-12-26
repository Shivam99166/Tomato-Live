import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
import random
import threading
import time
import uuid

from dotenv import load_dotenv
import httpx

load_dotenv(".env")


def _sign_webhook(secret: str, body: bytes) -> str:
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def run_simulation(
    base_url: str,
    num_orders: int,
    num_riders: int,
    seed: int,
    concurrency: int,
    webhook_secret: str,
) -> dict:
    rng = random.Random(seed)
    t_start = time.monotonic()
    client = httpx.Client(base_url=base_url, timeout=120.0)

    actors_res = client.post(
        "/api/eval/actors",
        json={
            "riders": num_riders,
            "restaurants": 1,
            "customers": max(1, min(20, num_orders)),
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    actors_res.raise_for_status()
    actors = actors_res.json()
    riders = actors["riders"]
    rest = actors["restaurants"][0]
    customers = actors["customers"]

    # Track initial positions
    rider_pos = {
        rd["id"]: [12.9716 + rng.uniform(-0.01, 0.01), 77.5946 + rng.uniform(-0.01, 0.01)]
        for rd in riders
    }

    stop_pings = threading.Event()
    errors: list[str] = []
    err_lock = threading.Lock()

    def _ping_all_riders() -> None:
        with httpx.Client(base_url=base_url, timeout=15.0) as ping_client:
            while not stop_pings.is_set():
                for rd in riders:
                    if stop_pings.is_set():
                        break
                    lat, lng = rider_pos[rd["id"]]
                    lat += rng.uniform(-0.0003, 0.0003)
                    lng += rng.uniform(-0.0003, 0.0003)
                    rider_pos[rd["id"]] = [lat, lng]
                    try:
                        ping_client.post(
                            f"/api/riders/{rd['id']}/location",
                            headers={"Authorization": f"Bearer {rd['token']}"},
                            json={"lat": lat, "lng": lng},
                        )
                    except Exception as exc:
                        with err_lock:
                            errors.append(f"ping:{exc}")
                stop_pings.wait(5.0)

    # Initial ping before orders become READY
    for rd in riders:
        lat, lng = rider_pos[rd["id"]]
        client.post(
            f"/api/riders/{rd['id']}/location",
            headers={"Authorization": f"Bearer {rd['token']}"},
            json={"lat": lat, "lng": lng},
        )

    ping_thread = threading.Thread(target=_ping_all_riders, daemon=True)
    ping_thread.start()

    ready_times: dict[str, float] = {}
    assign_latencies: list[float] = []
    order_assignments: dict[str, list[str]] = {}
    rider_active_peak: Counter[str] = Counter()
    delivered_orders: set[str] = set()
    state_lock = threading.Lock()

    def _create_and_ready_order(idx: int) -> str | None:
        cust = customers[idx % len(customers)]
        idem = f"sim-{seed}-{idx}-{uuid.uuid4()}"
        with httpx.Client(base_url=base_url, timeout=30.0) as oc:
            try:
                res = oc.post(
                    "/api/orders",
                    headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": idem},
                    json={"restaurant_id": rest["id"], "total": 150.0 + (idx % 50)},
                )
                res.raise_for_status()
                oid = res.json()["id"]

                wb = json.dumps(
                    {
                        "id": f"sim-evt-{seed}-{idx}-{uuid.uuid4()}",
                        "type": "payment.succeeded",
                        "data": {"order_id": oid, "amount": 150.0 + (idx % 50)},
                    }
                ).encode("utf-8")
                oc.post(
                    "/api/payments/webhook",
                    headers={"X-Signature": _sign_webhook(webhook_secret, wb), "Content-Type": "application/json"},
                    content=wb,
                ).raise_for_status()

                oc.post(
                    f"/api/orders/{oid}/status",
                    headers={"Authorization": f"Bearer {rest['token']}"},
                    json={"status": "ACCEPTED"},
                ).raise_for_status()
                oc.post(
                    f"/api/orders/{oid}/status",
                    headers={"Authorization": f"Bearer {rest['token']}"},
                    json={"status": "READY"},
                ).raise_for_status()

                with state_lock:
                    ready_times[oid] = time.monotonic()
                return oid
            except Exception as exc:
                with err_lock:
                    errors.append(f"order:{exc}")
                return None

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        created_ids = [oid for oid in pool.map(_create_and_ready_order, range(num_orders)) if oid]

    # Poll offers & deliver until all created orders are delivered or timeout
    deadline = time.monotonic() + max(45.0, num_orders * 0.6)

    def _rider_loop(rd: dict) -> None:
        with httpx.Client(base_url=base_url, timeout=20.0) as rc:
            while time.monotonic() < deadline:
                with state_lock:
                    if len(delivered_orders) >= len(created_ids):
                        return
                try:
                    of_res = rc.get(
                        f"/api/riders/{rd['id']}/offers",
                        headers={"Authorization": f"Bearer {rd['token']}"},
                    )
                    if of_res.status_code != 200:
                        time.sleep(0.5)
                        continue
                    offers = of_res.json().get("offers", [])
                    for offer in offers:
                        oid = offer["order_id"]
                        acp = rc.post(
                            f"/api/riders/{rd['id']}/offers/{offer['offer_id']}/accept",
                            headers={"Authorization": f"Bearer {rd['token']}"},
                        )
                        if acp.status_code == 200:
                            now = time.monotonic()
                            with state_lock:
                                order_assignments.setdefault(oid, []).append(rd["id"])
                                rider_active_peak[rd["id"]] += 1
                                if oid in ready_times:
                                    assign_latencies.append(now - ready_times[oid])
                            rc.post(
                                f"/api/orders/{oid}/status",
                                headers={"Authorization": f"Bearer {rd['token']}"},
                                json={"status": "PICKED_UP"},
                            )
                            rc.post(
                                f"/api/orders/{oid}/status",
                                headers={"Authorization": f"Bearer {rd['token']}"},
                                json={"status": "DELIVERED"},
                            )
                            with state_lock:
                                delivered_orders.add(oid)
                                rider_active_peak[rd["id"]] = max(0, rider_active_peak[rd["id"]] - 1)
                except Exception as exc:
                    with err_lock:
                        errors.append(f"rider:{exc}")
                time.sleep(0.5)

    with ThreadPoolExecutor(max_workers=min(concurrency, len(riders))) as pool:
        list(pool.map(_rider_loop, riders))

    stop_pings.set()
    ping_thread.join(timeout=2.0)

    elapsed = round(time.monotonic() - t_start, 2)
    duplicates = sum(1 for rids in order_assignments.values() if len(rids) > 1)
    cap_violations = sum(1 for cnt in rider_active_peak.values() if cnt > 2)

    return {
        "base_url": base_url,
        "orders_requested": num_orders,
        "orders_created": len(created_ids),
        "riders": num_riders,
        "assigned_count": len(order_assignments),
        "delivered_count": len(delivered_orders),
        "pending_count": len(created_ids) - len(delivered_orders),
        "duplicate_assignments": duplicates,
        "capacity_violations": cap_violations,
        "assignment_latency_p50_s": _percentile(assign_latencies, 50),
        "assignment_latency_p95_s": _percentile(assign_latencies, 95),
        "elapsed_s": elapsed,
        "errors_count": len(errors),
        "sample_errors": errors[:5],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato Live HTTP-only load & dispatch simulator")
    parser.add_argument("--base-url", default="https://tomato-live-0nwy.onrender.com")
    parser.add_argument("--orders", type=int, default=3)
    parser.add_argument("--riders", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()

    secret = os.environ.get("PAYMENT_WEBHOOK_SECRET", "")
    if not secret:
        raise SystemExit("PAYMENT_WEBHOOK_SECRET env var is required")

    result = run_simulation(
        base_url=args.base_url.rstrip("/"),
        num_orders=args.orders,
        num_riders=args.riders,
        seed=args.seed,
        concurrency=args.concurrency,
        webhook_secret=secret,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
