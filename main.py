import asyncio
import hashlib
import hmac
import json
import math
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_access_token, get_current_actor, require_roles
from app.config import settings
from app.db import AsyncSessionLocal, Base, engine, get_db
from app.models import (
    Actor,
    DispatchOffer,
    IdempotencyKey,
    Order,
    ProcessedWebhook,
    new_id,
)
from app.redis_client import redis_client
from app.worker import (
    RIDERS_GEO_KEY,
    enqueue_order_for_dispatch,
    run_dispatch_worker,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Database tables create panni, background dispatch worker-ah start pannum
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    worker_task = asyncio.create_task(run_dispatch_worker())
    yield
    worker_task.cancel()


app = FastAPI(title="Tomato Live API", version="1.0.0", lifespan=lifespan)


# --- Consistent Error Format (M1) ---
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.status_code, "message": str(exc.detail)}},
    )


# --- Health Check ---
@app.get("/health")
async def health():
    return {"status": "ok"}


# --- Order State Machine (M2) ---
ALLOWED_TRANSITIONS = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}


def serialize_order(order: Order) -> dict:
    return {
        "id": order.id,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "assigned_rider_id": order.assigned_rider_id,
        "status": order.status,
        "total": order.total,
        "items": order.items,
        "payment_status": order.payment_status,
        "pickup": {"lat": order.pickup_lat, "lng": order.pickup_lng},
        "dropoff": {"lat": order.dropoff_lat, "lng": order.dropoff_lng},
        "delay_reason": order.delay_reason,
    }


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


# --- Eval Actors Hook (Exact Contract) ---
class NearLocation(BaseModel):
    lat: float
    lng: float


class EvalActorsRequest(BaseModel):
    riders: int = Field(ge=0, le=500, default=0)
    restaurants: int = Field(ge=0, le=100, default=0)
    customers: int = Field(ge=0, le=500, default=0)
    near: NearLocation
    rider_capacity: int = Field(ge=1, le=10, default=2)


@app.post("/api/eval/actors")
async def create_eval_actors(req: EvalActorsRequest, db: AsyncSession = Depends(get_db)):
    if not settings.enable_eval:
        raise HTTPException(status_code=403, detail="Eval hook disabled")

    riders_out, restaurants_out, customers_out = [], [], []

    for i in range(req.riders):
        actor = Actor(
            id=new_id("rid"),
            role="rider",
            name=f"Rider {i+1}",
            lat=req.near.lat,
            lng=req.near.lng,
            capacity=req.rider_capacity,
        )
        db.add(actor)
        riders_out.append({
            "id": actor.id,
            "token": create_access_token(actor.id, "rider"),
            "capacity": actor.capacity,
        })

    for i in range(req.restaurants):
        actor = Actor(
            id=new_id("res"),
            role="restaurant",
            name=f"Restaurant {i+1}",
            lat=req.near.lat,
            lng=req.near.lng,
        )
        db.add(actor)
        restaurants_out.append({
            "id": actor.id,
            "token": create_access_token(actor.id, "restaurant"),
        })

    for i in range(req.customers):
        actor = Actor(
            id=new_id("cus"),
            role="customer",
            name=f"Customer {i+1}",
            lat=req.near.lat,
            lng=req.near.lng,
        )
        db.add(actor)
        customers_out.append({
            "id": actor.id,
            "token": create_access_token(actor.id, "customer"),
        })

    await db.commit()
    return {
        "riders": riders_out,
        "restaurants": restaurants_out,
        "customers": customers_out,
    }


# --- Orders API (M2) ---
class CreateOrderRequest(BaseModel):
    restaurant_id: str
    items: list = Field(default_factory=list)
    total: float = Field(gt=0)
    pickup_lat: float = 12.9716
    pickup_lng: float = 77.5946
    dropoff_lat: float = 12.9816
    dropoff_lng: float = 77.6046


@app.post("/api/orders", status_code=201)
async def create_order(
    req: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: dict = Depends(require_roles("customer", "admin")),
    db: AsyncSession = Depends(get_db),
):
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key header is required")

    existing = await db.get(IdempotencyKey, idempotency_key)
    if existing:
        return JSONResponse(status_code=200, content=existing.response_body)

    order = Order(
        id=new_id("ord"),
        customer_id=actor["id"],
        restaurant_id=req.restaurant_id,
        status="PLACED",
        total=req.total,
        items=req.items,
        pickup_lat=req.pickup_lat,
        pickup_lng=req.pickup_lng,
        dropoff_lat=req.dropoff_lat,
        dropoff_lng=req.dropoff_lng,
        payment_status="PENDING",
    )
    db.add(order)
    await db.flush()

    body = serialize_order(order)
    db.add(IdempotencyKey(key=idempotency_key, order_id=order.id, response_body=body))
    await db.commit()
    return body


@app.get("/api/orders/{order_id}")
async def get_order(
    order_id: str,
    actor: dict = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return serialize_order(order)


class UpdateStatusRequest(BaseModel):
    status: str


@app.post("/api/orders/{order_id}/status")
async def update_order_status(
    order_id: str,
    req: UpdateStatusRequest,
    actor: dict = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    new_status = req.status.upper()
    if new_status not in ALLOWED_TRANSITIONS.get(order.status, set()):
        raise HTTPException(
            status_code=409,
            detail=f"Illegal transition from {order.status} to {new_status}",
        )

    if new_status == "ACCEPTED" and order.payment_status != "SUCCEEDED":
        raise HTTPException(
            status_code=409,
            detail="Cannot accept order before payment succeeds",
        )

    order.status = new_status
    if new_status in {"DELIVERED", "CANCELLED"} and order.assigned_rider_id:
        rider = await db.get(Actor, order.assigned_rider_id)
        if rider and rider.active_order_count > 0:
            rider.active_order_count -= 1

    await db.commit()
    await db.refresh(order)

    # Food READY aagiyona background worker-ku dispatch panna anuppum
    if new_status == "READY":
        await enqueue_order_for_dispatch(order.id)

    return serialize_order(order)


# --- Payment Webhook (M6) ---
def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> bool:
    if not signature_header:
        return False
    parts = dict(
        item.split("=", 1) for item in signature_header.split(",") if "=" in item
    )
    t = parts.get("t")
    v1 = parts.get("v1")
    if not t or not v1:
        return False
    try:
        ts = int(t)
    except ValueError:
        return False
    if abs(int(time.time()) - ts) > 300:
        return False

    signed_payload = f"{t}.".encode() + raw_body
    expected = hmac.new(
        settings.webhook_secret.encode(),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, v1)


@app.post("/api/payments/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: AsyncSession = Depends(get_db),
):
    raw_body = await request.body()
    if not verify_webhook_signature(raw_body, x_signature):
        raise HTTPException(
            status_code=401, detail="Invalid or expired webhook signature"
        )

    payload = json.loads(raw_body)
    event_id = payload.get("id")
    event_type = payload.get("type")
    data = payload.get("data", {})
    order_id = data.get("order_id")

    if not event_id or not order_id:
        raise HTTPException(status_code=400, detail="Missing event id or order_id")

    existing = await db.get(ProcessedWebhook, event_id)
    if existing:
        return {"status": "already_processed", "event_id": event_id}

    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if event_type == "payment.succeeded":
        order.payment_status = "SUCCEEDED"
        if order.status == "PLACED":
            order.status = "ACCEPTED"

    db.add(ProcessedWebhook(event_id=event_id, order_id=order_id))
    await db.commit()
    return {"status": "ok", "event_id": event_id, "order_id": order_id}


# --- M3: Rider Locations (Redis GEO + 60s Online TTL) ---
class LocationPing(BaseModel):
    lat: float
    lng: float


@app.post("/api/riders/{rider_id}/location")
async def update_rider_location(
    rider_id: str,
    ping: LocationPing,
    actor: dict = Depends(require_roles("rider", "admin")),
):
    await redis_client.geoadd(RIDERS_GEO_KEY, (ping.lng, ping.lat, rider_id))
    await redis_client.setex(f"rider:online:{rider_id}", 60, "1")
    await redis_client.hset(
        f"rider:meta:{rider_id}",
        mapping={"lat": str(ping.lat), "lng": str(ping.lng), "ts": str(int(time.time()))},
    )
    return {"status": "ok", "rider_id": rider_id, "lat": ping.lat, "lng": ping.lng}


# --- M4: List Offers for a Rider (Exact Eval Hook) ---
@app.get("/api/riders/{rider_id}/offers")
async def list_rider_offers(
    rider_id: str,
    actor: dict = Depends(require_roles("rider", "admin")),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    rows = (
        await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.rider_id == rider_id,
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at > now,
            )
        )
    ).scalars().all()
    return {"offers": [{"offer_id": o.id, "order_id": o.order_id} for o in rows]}


# --- M4: Accept Offer (Concurrency-Safe with SELECT ... FOR UPDATE) ---
@app.post("/api/riders/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(
    rider_id: str,
    offer_id: str,
    actor: dict = Depends(require_roles("rider", "admin")),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)

    # 1. Lock offer row
    offer = (
        await db.execute(
            select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not offer or offer.rider_id != rider_id:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.status != "PENDING":
        raise HTTPException(
            status_code=409, detail=f"Offer is no longer pending ({offer.status})"
        )
    if offer.expires_at <= now:
        offer.status = "EXPIRED"
        await db.commit()
        await enqueue_order_for_dispatch(offer.order_id)
        raise HTTPException(status_code=409, detail="Offer expired")

    # 2. Lock order row (prevents double assignment)
    order = (
        await db.execute(
            select(Order).where(Order.id == offer.order_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not order or order.assigned_rider_id is not None or order.status != "READY":
        offer.status = "CANCELLED"
        await db.commit()
        raise HTTPException(
            status_code=409, detail="Order already assigned or not READY"
        )

    # 3. Lock rider row (enforces capacity)
    rider = (
        await db.execute(select(Actor).where(Actor.id == rider_id).with_for_update())
    ).scalar_one_or_none()
    if not rider or rider.active_order_count >= rider.capacity:
        raise HTTPException(status_code=409, detail="Rider at full capacity")

    # 4. Atomic assignment
    offer.status = "ACCEPTED"
    order.assigned_rider_id = rider_id
    rider.active_order_count += 1
    await db.commit()
    return {
        "status": "accepted",
        "order_id": order.id,
        "rider_id": rider_id,
        "offer_id": offer.id,
    }


# --- M5: Live Tracking SSE Stream with Dynamic ETA ---
@app.get("/api/orders/{order_id}/track")
async def track_order(order_id: str, db: AsyncSession = Depends(get_db)):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    async def event_stream():
        for _ in range(60):
            async with AsyncSessionLocal() as session:
                current = await session.get(Order, order_id)
                if not current:
                    break
                payload = {
                    "order_id": current.id,
                    "status": current.status,
                    "rider": None,
                    "eta_minutes": None,
                }
                if current.assigned_rider_id:
                    meta = await redis_client.hgetall(
                        f"rider:meta:{current.assigned_rider_id}"
                    )
                    if meta and "lat" in meta and "lng" in meta:
                        rlat, rlng = float(meta["lat"]), float(meta["lng"])
                        dist_km = haversine_km(
                            rlat, rlng, current.dropoff_lat, current.dropoff_lng
                        )
                        eta_min = max(1, round((dist_km / 25.0) * 60))
                        payload["rider"] = {
                            "id": current.assigned_rider_id,
                            "lat": rlat,
                            "lng": rlng,
                        }
                        payload["eta_minutes"] = eta_min
                yield f"data: {json.dumps(payload)}\n\n"
                if current.status in {"DELIVERED", "CANCELLED"}:
                    break
            await asyncio.sleep(2)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# --- M7: Grounded AI Support Endpoint ---
class SupportAskRequest(BaseModel):
    order_id: str
    question: str


@app.post("/api/support/ask")
async def support_ask(
    req: SupportAskRequest,
    actor: dict = Depends(get_current_actor),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, req.order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    delay_class = "NONE"
    if order.status == "PLACED" and order.payment_status != "SUCCEEDED":
        delay_class = "PAYMENT_PENDING"
    elif order.status == "READY" and not order.assigned_rider_id:
        delay_class = "RIDER_SEARCH"
    elif order.status == "ACCEPTED":
        delay_class = "RESTAURANT_PREP"
    elif order.status == "PICKED_UP":
        delay_class = "IN_TRANSIT"

    answer = (
        f"Order {order.id} is currently {order.status} (payment: {order.payment_status}). "
    )
    if order.assigned_rider_id:
        answer += f"Assigned rider: {order.assigned_rider_id}. "
    if delay_class != "NONE":
        answer += f"Current stage/delay classification: {delay_class}."

    return {
        "order_id": order.id,
        "status": order.status,
        "delay_classification": delay_class,
        "answer": answer.strip(),
        "tool_calls": [
            {"tool": "get_order", "order_id": order.id, "result_status": order.status}
        ],
    }