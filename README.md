# Tomato Live — Real-Time Food Delivery Backend

Live deployment for **AccioJob India AI Open (Round 2)**: an event-driven food delivery backend with idempotent order creation, HMAC-signed payment webhooks, Redis-backed async dispatch, and grounded AI order support.

## Live URLs
- **Base URL:** `https://tomato-live-backend-fvxy.onrender.com`
- **Health Check:** `https://tomato-live-backend-fvxy.onrender.com/health`
- **API Docs (Swagger):** `https://tomato-live-backend-fvxy.onrender.com/docs`

## Tech Stack
- **API:** FastAPI (Python) + Uvicorn
- **Database:** PostgreSQL
- **Queue / Cache:** Redis (dispatch queue & real-time worker loop)
- **Hosting:** Render (Web Service + managed Postgres + Redis)

## Core Features Implemented
1. **Eval Actors & Auth (`/api/eval/actors`)** — Creates test riders, restaurants, and customers with bearer tokens when `ENABLE_EVAL=true`.
2. **Idempotent Order Creation (`/api/orders`)** — Enforces `Idempotency-Key` so duplicate retries safely return the original order without double-charging.
3. **Signed Payment Webhooks (`/api/payments/webhook`)** — Verifies HMAC-SHA256 `X-Signature` (`t=<ts>,v1=<hex>`) using `WEBHOOK_SECRET` before marking payment `SUCCEEDED`.
4. **Live Rider Location & Async Dispatch** — Riders post coordinates (`/api/riders/{id}/location`); marking an order `READY` pushes to the Redis dispatch queue where the background worker (`worker.py`) creates rider offers and expires stale ones.
5. **Offer Acceptance (`/api/riders/{id}/offers/{offer_id}/accept`)** — Assigns the rider to the order.
6. **Grounded AI Order Support (`/api/support/ask`)** — Calls `get_order` to read live order/payment/rider state and returns grounded answers with `tool_calls` trace and delay classification.

## Environment Variables
- `DATABASE_URL` — PostgreSQL connection string
- `REDIS_URL` — Redis connection string
- `WEBHOOK_SECRET` — HMAC secret (`whsec_aiopen_r2_test`)
- `ENABLE_EVAL` — `true` (enables `/api/eval/actors`)

## Local / Live Verification
Run the end-to-end verification script:
```bash
pip install httpx
python test_live.py

## Environment Variables (`.env.example`)
See `.env.example` in the repo root. Never commit real credentials.

## Test Logins / Eval Actors
When `ENABLE_EVAL=true`, call `POST /api/eval/actors` to generate fresh test `rider`, `restaurant`, and `customer` IDs with bearer tokens for automated testing.

## Feature Status
- [x] Health check (`/health`) & Swagger docs (`/docs`)
- [x] Eval actors & bearer auth (`/api/eval/actors`)
- [x] Idempotent order creation (`/api/orders` with `Idempotency-Key`)
- [x] HMAC-SHA256 signed payment webhook (`/api/payments/webhook`)
- [x] Rider live location updates (`/api/riders/{id}/location`)
- [x] Redis-backed async dispatch worker & stale-offer expiry (`worker.py`)
- [x] Atomic offer acceptance (`/api/riders/{id}/offers/{offer_id}/accept`)
- [x] Grounded AI order support (`/api/support/ask` calling `get_order`)

## AI Usage Log
- Used AI assistance (Gemini) for Render deployment debugging (`ModuleNotFoundError: No module named 'app'` start-command fix), drafting `README.md` and `ARCHITECTURE.md`, and end-to-end verification walkthrough. All backend logic, testing, and deployment were reviewed and executed locally and on Render.
