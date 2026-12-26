import argparse
import asyncio
from collections import Counter
import hashlib
import hmac
import json
import os
import random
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


async def _post_with_retry(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    url: str,
    *,
    headers: dict | None = None,
    json_body: dict | None = None,
    content: bytes | None = None,
    max_retries: int = 3,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            async with sem:
                res = await client.post(url, headers=headers, json=json_body, content=content)
            if res.status_code in (502, 503, 504) and attempt < max_retries - 1:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            return res
        except (httpx.RequestError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt < max_retries - 1:
                await asyncio.sleep(0.5 * (2**attempt))
    assert last_exc is not None
    raise last_exc


async def run_simulation(
    base_url: str,
    num_orders: int,
    num_riders: int,
    seed: int,
    concurrency: int,
    timeout_s: float,
    webhook_secret: str,
) -> dict:
    rng = random.Random(seed)
    t_start = time.monotonic()
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=max(20, concurrency * 2), max_keepalive_connections=concurrency)

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0, limits=limits) as client:
        actors_res = await client.post(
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

        rider_pos = {
            rd["id"]: [12.9716 + rng.uniform(-0.01, 0.01), 77.5946 + rng.uniform(-0.01, 0.01)]
            for rd in riders
        }

        stop_event = asyncio.Event()
        errors: list[str] = []
        ping_failures = 0
        missed_pings = 0
        payment_failures = 0

        ready_times: dict[str, float] = {}
        assign_latencies: list[float] = []
        order_assignments: dict[str, list[str]] = {}
        rider_active_now: Counter[str] = Counter()
        rider_active_peak: Counter[str] = Counter()
        delivered_orders: set[str] = set()
        created_orders: set[str] = set()

        async def _ping_single_rider(rd: dict) -> None:
            nonlocal ping_failures
            lat, lng = rider_pos[rd["id"]]
            lat += rng.uniform(-0.0003, 0.0003)
            lng += rng.uniform(-0.0003, 0.0003)
            rider_pos[rd["id"]] = [lat, lng]
            try:
                async with sem:
                    res = await client.post(
                        f"/api/riders/{rd['id']}/location",
                        headers={"Authorization": f"Bearer {rd['token']}"},
                        json={"lat": lat, "lng": lng},
                    )
                if res.status_code != 200:
                    ping_failures += 1
                    errors.append(f"ping:{res.status_code}")
            except Exception as exc:
                ping_failures += 1
                errors.append(f"ping:{exc}")

        async def _location_scheduler() -> None:
            nonlocal missed_pings
            while not stop_event.is_set():
                cycle_start = time.monotonic()
                await asyncio.gather(*(_ping_single_rider(rd) for rd in riders))
                elapsed_cycle = time.monotonic() - cycle_start
                if elapsed_cycle > 5.0:
                    missed_pings += len(riders)
                sleep_for = max(0.0, 5.0 - elapsed_cycle)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=sleep_for)
                except asyncio.TimeoutError:
                    pass

        async def _rider_poller(rd: dict) -> None:
            while not stop_event.is_set():
                if len(created_orders) == num_orders and len(delivered_orders) >= len(created_orders):
                    return
                try:
                    async with sem:
                        of_res = await client.get(
                            f"/api/riders/{rd['id']}/offers",
                            headers={"Authorization": f"Bearer {rd['token']}"},
                        )
                    if of_res.status_code == 200:
                        for offer in of_res.json().get("offers", []):
                            oid = offer["order_id"]
                            if oid not in created_orders:
                                continue
                            async with sem:
                                acp = await client.post(
                                    f"/api/riders/{rd['id']}/offers/{offer['offer_id']}/accept",
                                    headers={"Authorization": f"Bearer {rd['token']}"},
                                )
                            if acp.status_code == 200:
                                now = time.monotonic()
                                order_assignments.setdefault(oid, []).append(rd["id"])
                                rider_active_now[rd["id"]] += 1
                                if rider_active_now[rd["id"]] > rider_active_peak[rd["id"]]:
                                    rider_active_peak[rd["id"]] = rider_active_now[rd["id"]]
                                if oid in ready_times:
                                    assign_latencies.append(now - ready_times[oid])

                                pu = await _post_with_retry(
                                    client,
                                    sem,
                                    f"/api/orders/{oid}/status",
                                    headers={"Authorization": f"Bearer {rd['token']}"},
                                    json_body={"status": "PICKED_UP"},
                                )
                                dl = await _post_with_retry(
                                    client,
                                    sem,
                                    f"/api/orders/{oid}/status",
                                    headers={"Authorization": f"Bearer {rd['token']}"},
                                    json_body={"status": "DELIVERED"},
                                )
                                if pu.status_code == 200 and dl.status_code == 200:
                                    async with sem:
                                        chk = await client.get(
                                            f"/api/orders/{oid}",
                                            headers={"Authorization": f"Bearer {rd['token']}"},
                                        )
                                    if chk.status_code == 200 and chk.json().get("status") == "DELIVERED":
                                        delivered_orders.add(oid)
                                rider_active_now[rd["id"]] = max(0, rider_active_now[rd["id"]] - 1)
                    elif of_res.status_code >= 500:
                        errors.append(f"offers:{of_res.status_code}")
                except Exception as exc:
                    errors.append(f"rider:{exc}")
                await asyncio.sleep(0.5)

        # Initial ping + start location & rider polling tasks BEFORE creating orders
        await asyncio.gather(*(_ping_single_rider(rd) for rd in riders))
        loc_task = asyncio.create_task(_location_scheduler())
        rider_tasks = [asyncio.create_task(_rider_poller(rd)) for rd in riders]

        async def _create_and_ready_order(idx: int) -> None:
            nonlocal payment_failures
            cust = customers[idx % len(customers)]
            idem = f"sim-{seed}-{idx}-{uuid.uuid4()}"
            evt_id = f"sim-evt-{seed}-{idx}-{uuid.uuid4()}"
            total = 150.0 + (idx % 50)
            try:
                res = await _post_with_retry(
                    client,
                    sem,
                    "/api/orders",
                    headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": idem},
                    json_body={"restaurant_id": rest["id"], "total": total},
                )
                res.raise_for_status()
                oid = res.json()["id"]
                created_orders.add(oid)

                wb = json.dumps(
                    {"id": evt_id, "type": "payment.succeeded", "data": {"order_id": oid, "amount": total}}
                ).encode("utf-8")
                pw = await _post_with_retry(
                    client,
                    sem,
                    "/api/payments/webhook",
                    headers={"X-Signature": _sign_webhook(webhook_secret, wb), "Content-Type": "application/json"},
                    content=wb,
                )
                if pw.status_code != 200:
                    payment_failures += 1
                    errors.append(f"payment:{pw.status_code}")
                    return

                acc = await _post_with_retry(
                    client,
                    sem,
                    f"/api/orders/{oid}/status",
                    headers={"Authorization": f"Bearer {rest['token']}"},
                    json_body={"status": "ACCEPTED"},
                )
                acc.raise_for_status()
                ready_times[oid] = time.monotonic()
                rdy = await _post_with_retry(
                    client,
                    sem,
                    f"/api/orders/{oid}/status",
                    headers={"Authorization": f"Bearer {rest['token']}"},
                    json_body={"status": "READY"},
                )
                rdy.raise_for_status()
            except Exception as exc:
                errors.append(f"order:{exc}")

        await asyncio.gather(*(_create_and_ready_order(i) for i in range(num_orders)))

        # Wait until all created orders are delivered or timeout_s is reached
        deadline = t_start + timeout_s
        while time.monotonic() < deadline:
            if len(delivered_orders) >= len(created_orders) and len(created_orders) > 0:
                break
            await asyncio.sleep(0.5)

        stop_event.set()
        loc_task.cancel()
        for rt in rider_tasks:
            rt.cancel()
        await asyncio.gather(loc_task, *rider_tasks, return_exceptions=True)

    elapsed = round(time.monotonic() - t_start, 2)
    duplicates = sum(1 for rids in order_assignments.values() if len(rids) > 1)
    cap_violations = sum(1 for cnt in rider_active_peak.values() if cnt > 2)

    return {
        "base_url": base_url,
        "orders_requested": num_orders,
        "orders_created": len(created_orders),
        "riders": num_riders,
        "assigned_count": len(order_assignments),
        "delivered_count": len(delivered_orders),
        "pending_count": len(created_orders) - len(delivered_orders),
        "payment_failures": payment_failures,
        "ping_failures": ping_failures,
        "missed_pings": missed_pings,
        "duplicate_assignments": duplicates,
        "capacity_violations": cap_violations,
        "max_rider_peak_capacity": max(rider_active_peak.values(), default=0),
        "assignment_latency_p50_s": _percentile(assign_latencies, 50),
        "assignment_latency_p95_s": _percentile(assign_latencies, 95),
        "elapsed_s": elapsed,
        "errors_count": len(errors),
        "sample_errors": errors[:5],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato Live async HTTP-only load & dispatch simulator")
    parser.add_argument("--base-url", default="https://tomato-live-0nwy.onrender.com")
    parser.add_argument("--orders", type=int, default=10)
    parser.add_argument("--riders", type=int, default=10)
    parser.add_argument("--seed", type=int, default=43)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    secret = os.environ.get("PAYMENT_WEBHOOK_SECRET", "")
    if not secret:
        raise SystemExit("PAYMENT_WEBHOOK_SECRET env var is required")

    result = asyncio.run(
        run_simulation(
            base_url=args.base_url.rstrip("/"),
            num_orders=args.orders,
            num_riders=args.riders,
            seed=args.seed,
            concurrency=args.concurrency,
            timeout_s=args.timeout,
            webhook_secret=secret,
        )
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
