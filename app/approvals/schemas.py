from datetime import datetime
from typing import Literal, Annotated
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator

Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    control_revision: Annotated[int, Field(strict=True, ge=1)]
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Reason is required")
        return value.strip()


class Submit(Action):
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    plan_hash: Hash
    sandbox_report_id: UUID
    dry_run_report_id: UUID
    expires_at: datetime | None = None
    compensation: Literal["none", "restore_pre_execution_replicas", "restore_pre_execution_resources"] = "none"

    @field_validator("expires_at")
    @classmethod
    def timezone(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("Timezone required")
        return value


class Decision(Action):
    approval_binding_hash: Hash
    plan_version: Annotated[int, Field(strict=True, ge=1)] | None = None
    plan_hash: Hash | None = None
