# Tomato Live — Food Delivery Dispatch & Live Tracking Backend

Backend build for **AccioJob India AI Open Round 2**.  
Built with **FastAPI**, **PostgreSQL** (SQLAlchemy + Alembic), **Redis/Valkey** (GEO, liveness TTL, queue, Pub/Sub), and **Server-Sent Events (SSE)**.

---

## Architecture
- **API Process (`app.main:app`):** Handles auth, orders, state transitions, signed payment webhooks, rider location pings, offer acceptance, SSE tracking, and AI support. Never dispatches inside HTTP requests.
- **Async Dispatch Worker (`app.workers.dispatch_worker`):** Separate process consuming `dispatch:ready_orders` via bounded `BRPOP` (`timeout=10s`), offering orders to the nearest online rider, expiring offers after 30s, and retrying the next rider.
- **Concurrency Safety:** `POST /api/riders/:id/offers/:offerId/accept` uses PostgreSQL `SELECT ... FOR UPDATE` row locks on `dispatch_offers`, `orders`, and `riders` to guarantee zero double assignments and zero capacity overflow.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full diagram, schema, and tradeoffs.

---

## Local Setup
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env with your PostgreSQL DATABASE_URL and Redis/Valkey REDIS_URL
.\.venv\Scripts\alembic.exe upgrade head
```

### Run Locally
```powershell
# Terminal 1: API
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000

# Terminal 2: Async Dispatch Worker
.\.venv\Scripts\python.exe -m app.workers.dispatch_worker
```

### Production Startup (Single Deployable)
```bash
./start.sh
```
Runs `alembic upgrade head`, supervises `app.workers.dispatch_worker` + `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`, and handles `SIGTERM`/`SIGINT` cleanly.

---

## Environment Variables
- `APP_NAME`, `ENV`, `DEBUG`
- `DATABASE_URL` (PostgreSQL SQLAlchemy URL)
- `REDIS_URL` (Redis/Valkey URL; `rediss://` uses `certifi` CA bundle)
- `JWT_SECRET`, `JWT_ALGORITHM`, `JWT_EXPIRE_MINUTES`
- `PAYMENT_WEBHOOK_SECRET`
- `ENABLE_EVAL_HOOKS` (`true` for eval/test actors)
- `LLM_API_KEY`, `LLM_MODEL` (Groq OpenAI-compatible tool calling; deterministic DB-grounded fallback used when unset)

---

## Live Deployment & Smoke Test
- **Live URL:** `https://tomato-live-0nwy.onrender.com` (OpenAPI: `https://tomato-live-0nwy.onrender.com/docs`)
- **Verified Black-Box E2E Flow (37.46s total):**
  - `GET /health` → `200` (`{"status": "ok", "postgres": true, "redis": true}`), `GET /docs` → `200`
  - `POST /api/eval/actors` → `200`
  - `POST /api/orders` (`Idempotency-Key`) → `200` (`IDEM_MATCH: True`), cross-customer `GET /api/orders/:id` → `403`
  - `POST /api/payments/webhook` (HMAC-SHA256) → `200` (`processed`)
  - `POST /api/orders/:id/status` (`ACCEPTED` → `READY`) → `200`, `200`
  - `POST /api/riders/:id/location` → `200`, background worker offer → `WORKER_OFFER_FOUND: True`, `POST /api/riders/:id/offers/:offerId/accept` → `200` (`ACCEPTED`)
  - `GET /api/orders/:id/track` (SSE) → received 4 live events (`['READY', 'READY', 'PICKED_UP', 'DELIVERED']`)
  - `POST /api/support/ask` → `200` (`mode: llm_tool_call`, `delay_classification: DELIVERED`)

## Feature Status & Test Results
All 9 automated tests pass (`.\.venv\Scripts\python.exe -m pytest -v` → **9 passed in 30.73s**):
- **M1:** JWT roles (`customer`, `restaurant`, `rider`, `admin`), Pydantic validation, consistent JSON error envelope, `/docs`.
- **M2:** Legal state machine (`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, `CANCELLED`), `Idempotency-Key` order creation.
- **M3:** `POST /api/riders/:id/location` (Redis `GEOADD` + 60s `SETEX` liveness TTL).
- **M4:** Async dispatch worker + `GET /api/riders/:id/offers` + atomic `POST /api/riders/:id/offers/:offerId/accept`. **100-rider / 300-order concurrency test:** 300/300 assigned, 0 pending, 0 double assignments, 0 capacity violations.
- **M5:** `GET /api/orders/:id/track` SSE stream with Haversine ETA.
- **M6:** `POST /api/payments/webhook` HMAC-SHA256 verification, 300s replay window, `event_id` idempotency.
- **M7:** `POST /api/support/ask` grounded in real DB telemetry & delay classification.

---

## G2 HTTP-Only Simulator (`scripts/simulator.py`)
Reproducible HTTP-only simulator using the real evaluator endpoints (`POST /api/eval/actors`, `POST /api/orders`, `POST /api/payments/webhook`, `POST /api/orders/:id/status`, `POST /api/riders/:id/location`, `GET /api/riders/:id/offers`, `POST /api/riders/:id/offers/:offerId/accept`):
```powershell
# Small smoke run (3 orders, 2 riders)
.\.venv\Scripts\python.exe scripts/simulator.py --base-url https://tomato-live-0nwy.onrender.com --orders 3 --riders 2 --seed 42 --concurrency 3

# Full 200-order / 100-rider run
.\.venv\Scripts\python.exe scripts/simulator.py --base-url https://tomato-live-0nwy.onrender.com --orders 200 --riders 100 --seed 42 --concurrency 10
```
- **3/2 Smoke Run (Render):** `orders_created: 3`, `assigned_count: 3`, `delivered_count: 3`, `pending_count: 0`, `duplicate_assignments: 0`, `capacity_violations: 0`, `p50: 16.826s`, `p95: 26.093s`, `elapsed: 57.97s`, `errors: 0`.
- **200/100 Run (Render Free Tier):** `orders_created: 199` (1 `502 Bad Gateway` on `/api/payments/webhook`), `assigned_count: 3`, `delivered_count: 3`, `pending_count: 196`, `duplicate_assignments: 0`, `capacity_violations: 0`, `p50: 460.551s`, `p95: 468.114s`, `elapsed: 814.99s` (single-process Render free tier + external DB/Redis RTT limits throughput under 200-order bursts).

## Limitations
- `POST /api/support/ask` uses deterministic DB-grounded responses when `LLM_API_KEY` is not set.
- Managed free-tier Redis/Valkey services have connection/command limits; `start.sh` uses 10s `BRPOP` and 10s expiry intervals to minimize idle commands.

## AI Usage Log
- Used AI coding assistance for Phase 0–5 scaffolding, SQLAlchemy/Alembic setup, concurrency-safe dispatch logic, SSE/support endpoints, and pytest integration tests; all outputs were verified by running real PostgreSQL + Aiven Valkey TLS tests.
