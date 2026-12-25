# Tomato Live — Implementation Plan & Tasks

## Phase 1: Project Setup & Core Infrastructure
- [x] Initialize Python project, `requirements.txt`, `.env.example`, `.gitignore`, `alembic`
- [x] Configure PostgreSQL + Redis connections and `docker-compose.yml` for local dev
- [x] Implement `app/core/config.py`, `app/core/security.py` (JWT + role guards), `app/core/errors.py`
- [x] Create SQLAlchemy models (`app/db/models.py`) & Alembic setup (`alembic/env.py`)
- [x] **Checkpoint:** PostgreSQL `tomato_live` connected (`SELECT 1` -> `1`), Alembic migration `68bc61dc72fe_init.py` applied, Redis TLS (`certifi` CA) `PING`/`GEOADD`/`GEOSEARCH`/`LPUSH`/`RPOP`/`PUBLISH` verified, `/health` returns `{"status":"ok","postgres":true,"redis":true}`, `pytest` passes.

## Phase 2: Actors, Orders, State Machine & Payments (M1, M2, M6)
- [x] Implement `POST /api/eval/actors` (env-gated)
- [x] Implement `POST /api/orders` with `Idempotency-Key` and `GET /api/orders/:id`
- [x] Implement `POST /api/orders/:id/status` with legal state transitions, role checks, and Redis queue enqueue on `READY`
- [x] Implement `POST /api/payments/webhook` (HMAC-SHA256, replay window, event `id` idempotency, paid gate)
- [x] **Checkpoint:** `pytest -v` 4/4 passed (Phase 1 + Phase 2 integration test).

## Phase 3: Location, Async Dispatch & Concurrency (M3, M4)
- [x] Implement `POST /api/riders/:id/location` (Redis `GEOADD`, 60s TTL, Pub/Sub)
- [x] Implement `app/workers/dispatch_worker.py` (Redis `BRPOP` queue consumer, 30s offer expiry, retry next rider)
- [x] Implement `GET /api/riders/:id/offers` and `POST /api/riders/:id/offers/:offerId/accept` (atomic `FOR UPDATE`, capacity release on `DELIVERED`/`CANCELLED`)
- [x] **Checkpoint:** `pytest -v` 9/9 passed in 30.73s against PostgreSQL + Aiven Valkey TLS. `test_phase3_concurrency_100_riders_300_orders` passed: 300/300 orders assigned, 0 pending, 0 double assignments, 0 capacity violations.

## Phase 4: Real-Time SSE & AI Support (M5, M7)
- [x] Implement `GET /api/orders/:id/track` (SSE stream with location, status, Haversine ETA)
- [x] Implement `POST /api/support/ask` with real order-data tool calls & delay classification
- [x] **Checkpoint:** `pytest -v` 9/9 passed (including Haversine ETA, delay classification, `POST /api/support/ask`).

## Phase 5: Docs, Deployment & Final Submission
- [ ] Write `README.md` (setup, `.env.example`, test logins, feature status, AI usage log)
- [ ] Deploy API + Worker + Postgres + Redis to cloud host (live until Jan 31)
- [ ] Run smoke & concurrency tests against live URL

---

## Final Submission Checklist
- [ ] Public fresh GitHub repository
- [ ] `README.md` with setup instructions, `.env.example`, test logins, feature status, and AI usage log
- [ ] `ARCHITECTURE.md` included in repo
- [ ] Working live URL (active until Jan 31)
- [ ] 3-line project summary
- [ ] Walkthrough video/notes ready
