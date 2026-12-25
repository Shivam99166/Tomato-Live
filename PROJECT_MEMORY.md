# Tomato Live — Project Memory

- **Phase 1 (Project Setup & Core Infrastructure)** — PostgreSQL & Alembic migrations verified; `pytest` 3/3 passed. Redis verification blocked on `REDIS_URL` scheme in `.env`.

## Confirmed Decisions
- **Stack:** Python FastAPI, PostgreSQL, SQLAlchemy, Alembic, Redis (geo, liveness TTL, queue, pub/sub), SSE.
- **Deployment Model:** One modular FastAPI deployable + one separate queue-driven async dispatch worker.
- **Concurrency Strategy:** PostgreSQL `SELECT ... FOR UPDATE` on `orders` and `riders` rows during offer acceptance to guarantee zero double assignment and zero capacity overflow.
- **No-Go:** Never dispatch inside the HTTP request.

## Files Created
- `REQUIREMENTS.md`
- `ARCHITECTURE.md`
- `TASKS.md`
- `PROJECT_MEMORY.md`

## Completed Tasks
- Inspected workspace (empty).
- Created Phase 0 planning documents.
- Phase 1: Created `.venv`, installed `requirements.txt`, implemented `app/core/config.py`, `app/core/errors.py`, `app/core/security.py`, `app/db/session.py`, `app/db/models.py`, `app/main.py` (`/health`), `alembic.ini`, `alembic/env.py`, and `tests/test_phase1.py`.
- Verified `.\.venv\Scripts\python.exe -m pytest -v` -> 3 passed (`test_docs_available`, `test_health_endpoint_shape`, `test_jwt_roundtrip`).
- Verified PostgreSQL `tomato_live` (`SELECT 1` -> `1`), generated & applied `alembic/versions/68bc61dc72fe_init.py`, verified 6 tables (`users`, `restaurants`, `riders`, `orders`, `dispatch_offers`, `payment_events`).
- Verified `.\.venv\Scripts\python.exe -m pytest -v` -> 3 passed.
- Redis check failed: `ValueError: Redis URL must specify one of the following schemes (redis://, rediss://, unix://)`.

## Pending Tasks
- Phase 1: Project setup, DB models, Alembic, JWT auth.
- Phase 2: Eval actors, orders, state machine, payment webhook.
- Phase 3: Location pings, async dispatch worker, atomic offer acceptance.
- Phase 4: SSE tracking & ETA, AI support tool calling.
- Phase 5: README, deployment, live verification.

## Unresolved Questions
1. Should `payment.succeeded` be required before `ACCEPTED` or before `READY`? (Currently assuming required before `ACCEPTED`).
2. Which cloud provider will be used for hosting (e.g., Render, Railway, Fly.io) and which LLM API key for `POST /api/support/ask`?

## Next Action
- Begin Phase 5: Write `README.md` (setup, `.env.example`, test logins, feature status, AI usage log), deploy API + Worker + Postgres + Valkey/Redis, and run live smoke tests.
