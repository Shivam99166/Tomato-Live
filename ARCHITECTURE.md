# Tomato Live — Architecture

## 1. High-Level Design
One modular FastAPI deployable + one separate queue-driven async worker process, backed by PostgreSQL (source of truth) and Redis (geo index, liveness TTLs, dispatch queue, SSE pub/sub).

```
[Client / Eval Harness]
        │
        ├── HTTP / SSE ──▶ [FastAPI App] ──▶ [PostgreSQL (Orders, Riders, Offers, Payments)]
        │                       │
        │                       ├── GEOADD / TTL / PubSub ──▶ [Redis]
        │                       │                               ▲
        │                       └── Enqueue READY order ────────┤
        │                                                       │
        └────────────────── SSE Stream ◀── Pub/Sub ◀── [Async Dispatch Worker]
```

---

## 2. Proposed Modules
- `app/main.py` — FastAPI app, routers, exception handlers, `/docs`
- `app/core/config.py` — Pydantic settings (DB, Redis, JWT, Webhook secret, AI key, `ENABLE_EVAL_HOOKS`)
- `app/core/security.py` — JWT creation/verification, role dependencies, HMAC-SHA256 verifier
- `app/db/models.py` — SQLAlchemy models
- `app/db/session.py` — Async/sync DB session & Alembic setup
- `app/services/order_service.py` — Idempotent creation, state machine, payment gate
- `app/services/location_service.py` — Redis `GEOADD`, 60s TTL liveness, `GEOSEARCH`
- `app/services/dispatch_service.py` — Offer creation, 30s expiry, atomic accept with capacity check
- `app/services/sse_service.py` — Redis Pub/Sub listener + Haversine ETA
- `app/services/support_service.py` — AI tool-calling agent querying real order/rider state
- `app/workers/dispatch_worker.py` — Separate process consuming Redis dispatch queue & expiring offers

---

## 3. Database Model (PostgreSQL)
- `users` (`id`, `role`, `name`, `created_at`)
- `restaurants` (`id`, `owner_id`, `lat`, `lng`)
- `riders` (`id`, `user_id`, `capacity`, `active_orders_count`, `lat`, `lng`, `last_ping_at`)
- `orders` (`id`, `customer_id`, `restaurant_id`, `rider_id`, `status`, `total`, `is_paid`, `idempotency_key`, `created_at`, `updated_at`)
- `dispatch_offers` (`id`, `order_id`, `rider_id`, `status` [`PENDING`, `ACCEPTED`, `EXPIRED`, `REJECTED`], `expires_at`, `created_at`)
- `payment_events` (`id`, `event_id` UNIQUE, `order_id`, `amount`, `processed_at`)

---

## 4. Key Data Flows
1. **Order & Payment:** `POST /api/orders` checks `Idempotency-Key` -> creates `PLACED` order. `POST /api/payments/webhook` verifies HMAC + timestamp + `event_id` -> sets `is_paid=True`.
2. **Dispatch:** `POST /api/orders/:id/status` (`READY`) -> updates DB & pushes `order_id` to Redis queue. Worker pops `order_id`, queries Redis `GEOSEARCH` for online riders (`TTL > 0`) with `active_orders_count < capacity`, creates `PENDING` offer (30s expiry). If unaccepted after 30s, marks `EXPIRED` and offers to next rider.
3. **Atomic Accept:** `POST /api/riders/:id/offers/:offerId/accept` runs a DB transaction with `SELECT ... FOR UPDATE` on both `order` and `rider`: verifies offer is `PENDING` & unexpired, `order.rider_id IS NULL`, and `rider.active_orders_count < rider.capacity`. Increments `active_orders_count` and assigns `order.rider_id`.
4. **Live Tracking:** Location pings update Redis GEO + TTL + publish to `order:{id}:track` channel. SSE endpoint streams updates + ETA.

---

## 5. Tradeoffs
- **Redis Queue vs. Celery/RabbitMQ:** Simple Redis list/stream (`BRPOP` / `XREAD`) avoids extra broker overhead and is easy to debug in 2 days.
- **DB `FOR UPDATE` vs. Redis-only locks:** PostgreSQL row locks guarantee zero double assignment and zero capacity overflow even under 300-order bursts.
