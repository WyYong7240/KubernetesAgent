from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import AnalysisRequestStatus, AutomationMode, ContextCompleteness, WorkOrderStatus


class WorkloadRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=253)
    uid: str | None = Field(default=None, max_length=256)


class FaultScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cluster: str = Field(min_length=1, max_length=253)
    namespace: str | None = Field(default=None, max_length=63)
    workload: WorkloadRef | None = None


class RootCause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=10_000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)


class RootCauseEventCreate(BaseModel):
    """Versioned canonical ingress contract for DAGGER and other event sources."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default="1.0", min_length=1, max_length=32)
    source: str = Field(min_length=1, max_length=64)
    external_event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime
    scope: FaultScope
    root_cause: RootCause
    correlation_key: str | None = Field(default=None, max_length=256)
    labels: dict[str, str] = Field(default_factory=dict, max_length=100)
    automation_mode: AutomationMode = AutomationMode.MANUAL_ONLY

    @field_validator("automation_mode")
    @classmethod
    def validate_supported_mode(cls, value: AutomationMode) -> AutomationMode:
        if value not in {AutomationMode.MANUAL_ONLY, AutomationMode.AUTO_TRIAGE}:
            raise ValueError("PR1 supports only manual_only and auto_triage")
        return value

    @field_validator("source")
    @classmethod
    def normalize_source(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not normalized:
            raise ValueError("source must not be blank")
        return normalized

    @field_validator("external_event_id")
    @classmethod
    def normalize_external_event_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("external_event_id must not be blank")
        return normalized


class RootCauseEventReceipt(BaseModel):
    event_id: UUID
    work_order_id: UUID
    status: WorkOrderStatus
    deduplicated: bool


class RootCauseEventDetailResponse(BaseModel):
    id: UUID
    source: str
    external_event_id: str
    schema_version: str
    correlation_key: str | None
    payload: dict[str, Any]
    payload_hash: str
    received_at: datetime


class AuditEventResponse(BaseModel):
    id: UUID
    event_type: str
    from_status: WorkOrderStatus | None
    to_status: WorkOrderStatus | None
    actor_type: str
    actor_id: str | None
    details: dict[str, Any]
    created_at: datetime


class WorkOrderResponse(BaseModel):
    id: UUID
    status: WorkOrderStatus
    automation_mode: AutomationMode
    control_mode: str = "manual"
    control_revision: int = 1
    mode_source: str = "event"
    agent_session_id: str | None = None
    priority: int
    attempt_count: int
    auto_retry_count: int = Field(description="Automatic context retries in the current manual attempt")
    analysis_generation: int = Field(default=0, description="Increments on every manual retry or re-analysis")
    next_run_at: datetime | None
    lease_owner: str | None
    lease_expires_at: datetime | None
    lease_generation: int
    processing_deadline_at: datetime | None
    last_error_code: str | None
    created_at: datetime
    updated_at: datetime
    allowed_actions: list[str] = Field(default_factory=list)
    is_demo: bool = False


class WorkOrderSummaryResponse(WorkOrderResponse):
    source: str | None
    root_cause_summary: str | None
    scope: dict[str, Any] | None


class WorkOrderPageResponse(BaseModel):
    items: list[WorkOrderSummaryResponse]
    total: int
    page: int
    page_size: int


class WorkOrderActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank")
        return value


class WorkOrderReanalysisRequest(BaseModel):
    """Optional body for an explicit re-analysis of a DIAGNOSED work order."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)
    context_version: int | None = Field(default=None, ge=1)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank when provided")
        return value


class FaultContextEvidenceResponse(BaseModel):
    id: str
    source: str
    operation: str
    status: str
    duration_ms: int
    bytes: int
    error_code: str | None = None
    note: str | None = None


class FaultContextResponse(BaseModel):
    id: UUID
    version: int
    completeness: ContextCompleteness
    collector_version: str
    collected_at: datetime
    context_hash: str
    cluster: str
    namespace: str
    workload: dict[str, Any]
    payload: dict[str, Any]
    evidence: list[FaultContextEvidenceResponse]
    errors: list[dict[str, Any]]


class AnalysisRequestResponse(BaseModel):
    id: UUID
    run_id: UUID
    status: AnalysisRequestStatus
    attempt_count: int
    analysis_generation: int
    context_version: int
    context_hash: str
    input_hash: str
    dispatch_attempts: int
    last_error_code: str | None
    agent_session_id: str | None
    result: dict[str, Any] | None = None
    result_version: int | None = None
    imported_at: datetime | None = None
    created_at: datetime


class WorkOrderDetailResponse(WorkOrderResponse):
    root_cause_events: list[RootCauseEventDetailResponse]
    audit_events: list[AuditEventResponse]
    context: FaultContextResponse | None = None
    analysis_request: AnalysisRequestResponse | None = None
    command_plans: list[dict[str, Any]] = Field(default_factory=list)

class SessionMessageResponse(BaseModel):
    role: str
    content: str
    run_id: UUID | None = None
    sequence: int
    created_at: datetime


class SessionRunResponse(BaseModel):
    run_id: UUID
    status: str
    attempts: int
    context_version: int
    created_at: datetime
    finished_at: datetime | None = None
    result_version: int | None = None
    error_code: str | None = None


class WorkOrderSessionResponse(BaseModel):
    """Read-only projection of the Agent session bound to a work order."""

    work_order_id: UUID
    agent_session_id: str
    run_id: UUID | None = None
    messages: list[SessionMessageResponse]
    runs: list[SessionRunResponse]
    command_plans: list[dict[str, Any]] = Field(default_factory=list)
