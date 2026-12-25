# Tomato Live — Requirements & Acceptance Criteria

**Event:** AccioJob India AI Open Round 2 (Backend Build)  
**Deadline:** 27 Dec, 11:59 PM IST  
**Scale Target:** 50,000 daily orders; Concurrency test: 100 riders, 300 orders in 2 minutes with zero double assignment.

---

## 1. Scoring Priorities (100 Points)
| Area | Weight | Priority |
|---|---|---|
| Concurrent Dispatch (M4) | 20 | P0 |
| Order States & Idempotency (M2) | 15 | P0 |
| Realtime Tracking & ETA (M5) | 15 | P0 |
| Auth & API Contract (M1) | 10 | P0 |
| Location Pings & Geo Search (M3) | 10 | P0 |
| Payment Webhook (M6) | 10 | P0 |
| AI Support (M7) | 10 | P0 |
| Engineering, Docs & Tests | 10 | P0 |
| Bonus Features (e.g., 200/100 simulator) | — | P2 (only after M1–M7 pass) |

---

## 2. Mandatory Requirements & Acceptance Criteria

### M1: Authentication, Roles & API Contract
- **Roles:** `customer`, `restaurant`, `rider`, `admin` via JWT.
- **Validation & Errors:** Pydantic request validation; consistent JSON error envelope (`code`, `message`, `details`).
- **Docs:** OpenAPI available at `/docs`.

### M2: Order State Machine & Idempotency
- **States:** `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED` (plus `CANCELLED`).
- **Rules:** Enforce legal transitions only; enforce role permissions per transition; support cancellation rules (e.g. customer/restaurant before `PICKED_UP`, admin override).
- **Idempotency:** `POST /api/orders` requires `Idempotency-Key` header; duplicate key returns the original order without creating a second record.
- **Order JSON:** Must include `id`, `status`, `total`.

### M3: Rider Location & Geo Search
- **Pings:** `POST /api/riders/:id/location` accepts location updates every 5s.
- **Geo Index:** Stored in Redis (`GEOADD` / `GEOSEARCH`) for fast radius queries.
- **Liveness:** Rider marked offline after 60s without a ping (via Redis TTL key).

### M4: Concurrent Dispatch & Offers
- **Async Dispatch:** Triggered asynchronously via Redis queue when order transitions to `READY` (never inside the HTTP request).
- **Offer Lifecycle:** Offer to nearest available online rider within radius; expires after 30s, then moves to next nearest rider.
- **Concurrency Safety:** `POST /api/riders/:id/offers/:offerId/accept` must prevent double assignment and rider capacity overflow (atomic DB transaction / row lock + Redis lock).

### M5: Real-Time SSE Tracking & ETA
- **Endpoint:** `GET /api/orders/:id/track` (Server-Sent Events).
- **Payload:** Streams live rider location, order status, and calculated ETA.

### M6: Signed Payment Webhook
- **Endpoint:** `POST /api/payments/webhook`
- **Security:** Verify `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret,"<t>.<raw body>")>` using organizer's designated test secret via env var.
- **Idempotency & Replay:** Reject stale timestamps; deduplicate by event `id`.
- **Gate:** Only `ACCEPTED` / paid orders may proceed (or payment marks order paid before/at acceptance).

### M7: AI Support via Tool Calling
- **Endpoint:** `POST /api/support/ask`
- **Behavior:** Uses actual order-data tool calls (no invented status) to answer "where is my order", "why late", and delay classification.

---

## 3. Exact API & Test Hook Contract
- `POST /api/orders` (`Idempotency-Key` header)
- `POST /api/orders/:id/status`
- `POST /api/riders/:id/location`
- `POST /api/riders/:id/offers/:offerId/accept`
- `GET /api/orders/:id`
- `GET /api/orders/:id/track` (SSE)
- `POST /api/support/ask`
- `POST /api/eval/actors` (env-enabled):
  - Input: `{"riders":n,"restaurants":n,"customers":n,"near":{"lat":...,"lng":...},"rider_capacity":2}`
  - Output: `riders` array of `{id, token, capacity}`; `restaurants` and `customers` arrays of `{id, token}`.
- `GET /api/riders/:id/offers`: returns `{"offers":[{"offer_id":...,"order_id":...}]}`.
- `POST /api/payments/webhook`: body `{"id":...,"type":"payment.succeeded","data":{"order_id":...,"amount":...}}`.

---

## 4. Assumptions & Unresolved Contract Details
1. **Payment vs. `ACCEPTED`:** Assumed orders start `PLACED` (unpaid) and `payment.succeeded` marks `is_paid=True`, which is required before restaurant can move order to `ACCEPTED` (or `ACCEPTED` requires `is_paid=True`).
2. **Actor Auth:** `POST /api/eval/actors` is gated by an env flag (e.g., `ENABLE_EVAL_HOOKS=true`).
3. **AI Provider:** Will use an LLM API (e.g., Gemini/OpenAI via env key) with deterministic fallback if key is absent, always backed by real DB tool calls.
4. **ETA Calculation:** Haversine distance / average speed (e.g., 25 km/h) + prep/pickup buffer.
