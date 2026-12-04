from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import String, Integer, DateTime, JSON, Uuid, ForeignKey, UniqueConstraint, CheckConstraint, Index, text, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_key: Mapped[UUID] = mapped_column(Uuid, unique=True, nullable=False)
    work_order_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("command_plans.id", ondelete="RESTRICT"), nullable=False)
    validation_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("validation_requests.id", ondelete="RESTRICT"), unique=True, nullable=False)
    binding: Mapped[dict] = mapped_column(JSON, nullable=False)
    binding_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    requester: Mapped[dict] = mapped_column(JSON, nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ApprovalEvent(Base):
    __tablename__ = "approval_events"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    approval_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("approval_requests.id", ondelete="RESTRICT"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    request_key: Mapped[UUID] = mapped_column(Uuid, unique=True, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[dict] = mapped_column(JSON, nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_state: Mapped[str] = mapped_column(String(32), nullable=False)
    effective_state: Mapped[str] = mapped_column(String(32), nullable=False)
    resulting_control_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    observation: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint("approval_id", "sequence", name="uq_approval_sequence"),
        CheckConstraint("sequence >= 1 AND resulting_control_revision >= 1", name="ck_approval_event_counts"),
        CheckConstraint("action IN ('REQUESTED','APPROVED','REJECTED','WITHDRAWN','REVOKED','EXPIRED','INVALIDATED')", name="ck_approval_event_action"))


class ApprovalState(Base):
    __tablename__ = "approval_states"
    approval_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("approval_requests.id", ondelete="RESTRICT"), primary_key=True)
    work_order_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    last_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint("state IN ('PENDING','APPROVED','REJECTED','WITHDRAWN','REVOKED','EXPIRED','INVALIDATED')", name="ck_approval_state"),
        CheckConstraint("last_sequence >= 1", name="ck_approval_state_sequence"),
        Index("uq_approval_open_order", "work_order_id", unique=True,
            postgresql_where=text("closed_at IS NULL"), sqlite_where=text("closed_at IS NULL")))
