from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


Intent = Literal["query", "change"]
RiskLevel = Literal["low", "medium", "high"]


class CommandSpec(BaseModel):
    """Normalized kubectl invocation; execution would use these params, not display text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: Literal["kubectl"] = "kubectl"
    subcommand: Literal["get", "describe", "logs", "top", "rollout", "scale", "restart", "resources", "rollback"]
    namespace: str = Field(min_length=1, max_length=63)
    resource_kind: Literal["Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob", "Service", "Endpoints", "Event"]
    resource_name: str | None = Field(default=None, max_length=253)
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("arguments")
    @classmethod
    def validate_argument_types(cls, arguments):
        for key, value in arguments.items():
            if key in {"replicas", "tail", "revision"}:
                if type(value) is not int:
                    raise ValueError("Numeric command arguments must be integers")
            elif not isinstance(value, str):
                raise ValueError("Command arguments must be scalar strings")
        return arguments


class Precondition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    name: str
    uid: str | None = None
    resource_version: str | None = None
    replicas: int | None = Field(default=None, ge=0)


class RollbackPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = Field(min_length=1, max_length=500)
    command_spec: CommandSpec


class VerificationCondition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    metric: Literal["deployment_available_replicas", "pod_ready_ratio", "error_rate", "latency_p95_seconds"]
    operator: Literal["<", "<=", ">", ">=", "=="]
    threshold: float
    window_seconds: int = Field(default=300, ge=30, le=3600)


class CommandPlanDraft(BaseModel):
    """Candidate plan produced by the Agent; the control plane validates it independently."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    intent: Intent
    display_command: str = Field(min_length=1, max_length=500)
    command_spec: CommandSpec
    preconditions: list[Precondition] = Field(default_factory=list, max_length=10)
    expected_change: str | None = Field(default=None, max_length=500)
    risk_level: RiskLevel = "low"
    rollback: RollbackPlan | None = None
    failure_action: Literal["restore_replicas", "restore_resources", "escalate_manual"] | None = None
    verification: list[VerificationCondition] = Field(default_factory=list, max_length=10)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    rationale: str = Field(default="", max_length=2000)


QUERY_SUBCOMMANDS = frozenset({"get", "describe", "logs", "top"})
CHANGE_SUBCOMMANDS = frozenset({"scale", "restart", "resources", "rollback"})
PLAN_SCHEMA_VERSION = "1.0"


def canonical_plan_hash(draft: CommandPlanDraft) -> str:
    """Stable hash of the normalized plan, independent of field insertion order."""
    payload = draft.model_dump(mode="json", exclude={"display_command", "rationale"})
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def plan_intent_for(spec: CommandSpec) -> Intent:
    if spec.subcommand == "rollout":
        return "query"
    return "change" if spec.subcommand in CHANGE_SUBCOMMANDS else "query"
