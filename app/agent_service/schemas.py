from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agent_service.errors import DraftRejected


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0, le=1)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class DiagnosisOutput(BaseModel):
    """Structured diagnosis the model must return; no free-form command text here."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=4000)
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=10)
    missing_information: list[str] = Field(default_factory=list, max_length=20)
    observations: dict[str, Any] = Field(default_factory=dict)


class CommandSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(default="kubectl", max_length=32)
    subcommand: str = Field(min_length=1, max_length=32)
    namespace: str | None = Field(default=None, max_length=63)
    resource_kind: str | None = Field(default=None, max_length=64)
    resource_name: str | None = Field(default=None, max_length=253)
    arguments: dict[str, Any] = Field(default_factory=dict)


class CommandDraft(BaseModel):
    """Display-only proposal; the control plane validates it before any execution."""

    model_config = ConfigDict(extra="forbid")

    display_command: str = Field(min_length=1, max_length=500)
    command_spec: CommandSpec
    risk_level: str = Field(default="low", max_length=16)
    rationale: str = Field(default="", max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class PlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drafts: list[CommandDraft] = Field(default_factory=list, max_length=5)


READ_ONLY_SUBCOMMANDS = frozenset({"get", "describe", "logs", "top", "rollout"})
ALLOWED_RISK_LEVELS = frozenset({"low", "medium", "high"})


def validate_draft(draft: CommandDraft) -> CommandDraft:
    """Reject drafts that already violate the read-only display contract."""
    if draft.command_spec.tool != "kubectl":
        raise DraftRejected("Only kubectl drafts are accepted in PR5")
    if draft.command_spec.subcommand not in READ_ONLY_SUBCOMMANDS:
        raise DraftRejected("Only read-only kubectl subcommands are accepted in PR5")
    if draft.risk_level not in ALLOWED_RISK_LEVELS:
        raise DraftRejected("Unknown risk level")
    return draft
