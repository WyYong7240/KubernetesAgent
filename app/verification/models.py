from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import Uuid, ForeignKey, String, Integer, JSON, DateTime, CheckConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class VerificationRun(Base):
    __tablename__ = "verification_runs"
    id: Mapped[UUID] = mapped_column(Uuid,primary_key=True,default=uuid4)
    execution_id: Mapped[UUID] = mapped_column(Uuid,ForeignKey("execution_runs.id"),unique=True,nullable=False)
    binding: Mapped[dict] = mapped_column(JSON,nullable=False)
    status: Mapped[str] = mapped_column(String(32),nullable=False,default="OBSERVING")
    next_sample_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False,index=True)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(Integer,nullable=False,default=0)
    compensation_attempts: Mapped[int] = mapped_column(Integer,nullable=False,default=0)
    recovery: Mapped[dict] = mapped_column(JSON,nullable=False,default=dict)
    result: Mapped[dict] = mapped_column(JSON,nullable=False,default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False,server_default=func.now())
    __table_args__ = (CheckConstraint("status IN ('OBSERVING','COMPENSATING','SUBMITTING','ROLLBACK_OBSERVING','COMPLETE','ESCALATED')",name="ck_verification_status"),
        CheckConstraint("compensation_attempts BETWEEN 0 AND 1 AND generation >= 0",name="ck_verification_counts"))
