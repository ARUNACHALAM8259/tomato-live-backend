# Architecture — Tomato Live Backend

## High-Level Flow
```text
Client / Eval Suite
   │
   ▼
FastAPI Server (Render Web Service)
   ├──► PostgreSQL (Orders, Actors, Payments, Offers)
   ├──► Redis (Dispatch Queue: BLPOP / RPUSH)
   │        │
   │        ▼
   │   Background Worker (worker.py)
   │   - Dispatches READY orders to riders
   │   - Expires stale offers
   │
   └──► Grounded AI Support (/api/support/ask)
        - Calls get_order tool against live DB
        - Returns status, delay classification & tool trace
