from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import String, Integer, Boolean, DateTime, JSON, Uuid, ForeignKey, Index, CheckConstraint, UniqueConstraint, text, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class ExecutionRun(Base):
    __tablename__ = "execution_runs"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_key: Mapped[UUID] = mapped_column(Uuid, unique=True, nullable=False)
    work_order_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("work_orders.id"), nullable=False)
    approval_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("approval_requests.id"), unique=True, nullable=False)
    binding: Mapped[dict] = mapped_column(JSON, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    cluster: Mapped[str] = mapped_column(String(128), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    target_name: Mapped[str] = mapped_column(String(253), nullable=False)
    target_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(128))
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('QUEUED','PRECHECK','SUBMITTING','APPLIED','REJECTED','CANCELED','UNKNOWN','ESCALATED')", name="ck_execution_status"),
        CheckConstraint("generation >= 0 AND sequence >= 0", name="ck_execution_counts"),
        Index("uq_execution_target_name", "cluster", "namespace", "target_name", unique=True,
              postgresql_where=text("active"), sqlite_where=text("active")),
        Index("uq_execution_target_uid", "cluster", "target_uid", unique=True,
              postgresql_where=text("active"), sqlite_where=text("active")),
    )


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    execution_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("execution_runs.id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "sequence", name="uq_execution_event_sequence"),)
