import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    String, Integer, Float, DateTime, ForeignKey, CheckConstraint, JSON, Text
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db import Base


def new_id(prefix: str = "") -> str:
    uid = uuid.uuid4().hex[:12]
    return f"{prefix}_{uid}" if prefix else uid


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Actor(Base):
    """Stores customers, restaurants, riders, and admins."""
    __tablename__ = "actors"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("act"))
    role: Mapped[str] = mapped_column(String(32), nullable=False)  # customer, restaurant, rider, admin
    name: Mapped[str] = mapped_column(String(128), default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    capacity: Mapped[int] = mapped_column(Integer, default=2)
    active_order_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        CheckConstraint("active_order_count >= 0", name="ck_active_orders_non_negative"),
        CheckConstraint("active_order_count <= capacity", name="ck_active_orders_lte_capacity"),
    )


class Order(Base):
    """Stores food orders and tracks state transitions."""
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ord"))
    customer_id: Mapped[str] = mapped_column(String(64), ForeignKey("actors.id"), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(64), ForeignKey("actors.id"), nullable=False)
    assigned_rider_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("actors.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PLACED")
    total: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    items: Mapped[dict | list] = mapped_column(JSON, default=list)
    pickup_lat: Mapped[float] = mapped_column(Float, default=12.9716)
    pickup_lng: Mapped[float] = mapped_column(Float, default=77.5946)
    dropoff_lat: Mapped[float] = mapped_column(Float, default=12.9816)
    dropoff_lng: Mapped[float] = mapped_column(Float, default=77.6046)
    payment_status: Mapped[str] = mapped_column(String(32), default="PENDING")  # PENDING, SUCCEEDED
    delay_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DispatchOffer(Base):
    """Offers sent to riders when an order is READY (30-second expiry)."""
    __tablename__ = "dispatch_offers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("off"))
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.id"), nullable=False, index=True)
    rider_id: Mapped[str] = mapped_column(String(64), ForeignKey("actors.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")  # PENDING, ACCEPTED, EXPIRED, CANCELLED
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IdempotencyKey(Base):
    """Prevents duplicate orders when clients retry POST /api/orders."""
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.id"), nullable=False)
    response_body: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProcessedWebhook(Base):
    """Prevents replay/duplicate processing of payment webhooks."""
    __tablename__ = "processed_webhooks"

    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)