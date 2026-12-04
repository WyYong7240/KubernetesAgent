from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import String, Integer, DateTime, JSON, Uuid, ForeignKey, UniqueConstraint, CheckConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Rollout(Base):
    __tablename__ = "rollouts"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_key: Mapped[UUID] = mapped_column(Uuid, unique=True, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    binding: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('RUNNING','PAUSED','COMPLETE')", name="ck_rollout_status"),
        CheckConstraint("revision >= 1", name="ck_rollout_revision"),
    )


class RolloutMember(Base):
    __tablename__ = "rollout_members"
    work_order_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("work_orders.id"), primary_key=True)
    rollout_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("rollouts.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    execution_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("execution_runs.id"), unique=True)
    __table_args__ = (
        UniqueConstraint("rollout_id", "position", name="uq_rollout_position"),
        CheckConstraint("position >= 0", name="ck_rollout_position"),
    )
