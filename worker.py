import asyncio
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from app.db import AsyncSessionLocal
from app.models import Actor, DispatchOffer, Order, new_id
from app.redis_client import redis_client

DISPATCH_QUEUE = "queue:dispatch"
RIDERS_GEO_KEY = "riders:geo"
OFFER_TTL_SECONDS = 30
SEARCH_RADIUS_KM = 10.0


async def enqueue_order_for_dispatch(order_id: str):
    """Push an order ID onto the Redis dispatch queue."""
    await redis_client.rpush(DISPATCH_QUEUE, order_id)


async def find_nearest_available_rider(db, lat: float, lng: float, excluded_rider_ids: set[str]) -> Actor | None:
    """Find the closest ONLINE rider with spare capacity using Redis GEO."""
    nearby = await redis_client.geosearch(
        RIDERS_GEO_KEY,
        longitude=lng,
        latitude=lat,
        radius=SEARCH_RADIUS_KM,
        unit="km",
        sort="ASC",
        count=20,
    )
    for rider_id in nearby:
        if rider_id in excluded_rider_ids:
            continue
        # M3 rule: silent > 60s means online TTL key expired
        is_online = await redis_client.exists(f"rider:online:{rider_id}")
        if not is_online:
            continue
        rider = await db.get(Actor, rider_id)
        if rider and rider.role == "rider" and rider.active_order_count < rider.capacity:
            return rider
    return None


async def dispatch_order(order_id: str):
    """Create a 30-second offer for the nearest eligible rider."""
    async with AsyncSessionLocal() as db:
        order = await db.get(Order, order_id)
        if not order or order.status != "READY" or order.assigned_rider_id is not None:
            return

        # Skip if there is already an active (unexpired) PENDING offer for this order
        now = datetime.now(timezone.utc)
        active_offer = (await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.order_id == order_id,
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at > now,
            )
        )).scalar_one_or_none()
        if active_offer:
            return

        # Don't re-offer to riders who already got an offer for this order
        past_offers = (await db.execute(
            select(DispatchOffer.rider_id).where(DispatchOffer.order_id == order_id)
        )).scalars().all()
        excluded = set(past_offers)

        rider = await find_nearest_available_rider(db, order.pickup_lat, order.pickup_lng, excluded)
        if not rider:
            # Retry later if no rider is free right now
            await asyncio.sleep(2)
            await enqueue_order_for_dispatch(order_id)
            return

        offer = DispatchOffer(
            id=new_id("off"),
            order_id=order_id,
            rider_id=rider.id,
            status="PENDING",
            expires_at=now + timedelta(seconds=OFFER_TTL_SECONDS),
        )
        db.add(offer)
        await db.commit()


async def expire_stale_offers():
    """Expire PENDING offers older than 30s and re-queue their orders."""
    async with AsyncSessionLocal() as db:
        now = datetime.now(timezone.utc)
        stale_offers = (await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at <= now,
            )
        )).scalars().all()
        for offer in stale_offers:
            offer.status = "EXPIRED"
            await enqueue_order_for_dispatch(offer.order_id)
        if stale_offers:
            await db.commit()


async def run_dispatch_worker():
    """Background loop reading from the Redis queue and expiring stale offers."""
    while True:
        try:
            await expire_stale_offers()
            item = await redis_client.blpop(DISPATCH_QUEUE, timeout=1)
            if item:
                _, order_id = item
                await dispatch_order(order_id)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[worker] error: {e}")
            await asyncio.sleep(1)