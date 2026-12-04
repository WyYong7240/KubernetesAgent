from __future__ import annotations

from typing import Any
import re
import shlex

from pydantic import BaseModel, ConfigDict, Field

from app.agent_service.errors import DraftRejected
from app.policy.schemas import CommandPlanDraft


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
    candidates: list[CommandPlanDraft] = Field(default_factory=list, max_length=5)


READ_ONLY_SUBCOMMANDS = frozenset({"get", "describe", "logs", "top", "rollout"})
ALLOWED_RISK_LEVELS = frozenset({"low", "medium", "high"})
RESOURCE_ALIASES = {
    "pod": "Pod", "pods": "Pod", "po": "Pod",
    "deployment": "Deployment", "deployments": "Deployment", "deploy": "Deployment",
    "replicaset": "ReplicaSet", "replicasets": "ReplicaSet", "rs": "ReplicaSet",
    "statefulset": "StatefulSet", "statefulsets": "StatefulSet", "sts": "StatefulSet",
    "daemonset": "DaemonSet", "daemonsets": "DaemonSet", "ds": "DaemonSet",
    "job": "Job", "jobs": "Job", "cronjob": "CronJob", "cronjobs": "CronJob", "cj": "CronJob",
    "service": "Service", "services": "Service", "svc": "Service",
    "endpoints": "Endpoints", "ep": "Endpoints", "event": "Event", "events": "Event",
}
VALUE_FLAGS = {
    "-n": "namespace", "--namespace": "namespace", "-o": "output", "--output": "output",
    "-l": "selector", "--selector": "selector", "--field-selector": "field_selector",
    "-c": "container", "--container": "container", "--tail": "tail", "--since": "since",
    "--timeout": "timeout", "--revision": "revision", "--limit-bytes": "limit_bytes",
}
BOOL_FLAGS = {"--previous": "previous", "-p": "previous", "--timestamps": "timestamps",
              "--watch": "watch", "-w": "watch", "--show-labels": "show_labels"}
VERB_FLAGS = {
    "get": {"output", "selector", "field_selector", "watch", "show_labels"},
    "describe": {"selector"},
    "logs": {"container", "tail", "previous", "since", "timestamps", "limit_bytes"},
    "top": {"selector"},
    "rollout": {"timeout", "watch", "revision"},
}


def _argument_value(key: str, value: Any) -> str:
    if key in BOOL_FLAGS.values():
        if str(value).lower() not in {"true", "false"}:
            raise DraftRejected("Invalid boolean argument")
        return str(value).lower()
    if isinstance(value, (dict, list, bool)) or value is None:
        raise DraftRejected("Invalid command argument")
    return str(value)


def validate_draft(draft: CommandDraft, *, namespace: str | None = None) -> CommandDraft:
    """Small, fail-closed PR5 display contract, not a PR6 execution policy.

    Only a fixed read-only grammar is accepted. No shell is invoked, and display
    text must agree with the structured proposal, including namespace and flags.
    """
    if draft.command_spec.tool != "kubectl":
        raise DraftRejected("Only kubectl drafts are accepted in PR5")
    if draft.command_spec.subcommand not in READ_ONLY_SUBCOMMANDS:
        raise DraftRejected("Only read-only kubectl subcommands are accepted in PR5")
    if draft.risk_level not in ALLOWED_RISK_LEVELS:
        raise DraftRejected("Unknown risk level")
    spec = draft.command_spec
    if not spec.namespace or (namespace is not None and spec.namespace != namespace):
        raise DraftRejected("Draft namespace is outside the authorized scope")
    if re.search(r"[;&|><`$\\\r\n\x00]", draft.display_command):
        raise DraftRejected("Shell syntax is not accepted in read-only drafts")
    try:
        tokens = shlex.split(draft.display_command)
    except ValueError as error:
        raise DraftRejected("Invalid command quoting") from error
    if tokens[:2] != ["kubectl", spec.subcommand]:
        raise DraftRejected("Display command does not match command_spec")
    positional, flags = [], {}
    index = 2
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-"):
            flag, separator, value = token.partition("=")
            key = VALUE_FLAGS.get(flag) or BOOL_FLAGS.get(flag)
            if key is None or key in flags:
                raise DraftRejected("Unsupported or duplicate read-only flag")
            if flag in VALUE_FLAGS:
                if not separator:
                    index += 1
                    if index >= len(tokens) or tokens[index].startswith("-"):
                        raise DraftRejected("Missing flag value")
                    value = tokens[index]
            elif not separator:
                value = "true"
            flags[key] = _argument_value(key, value)
        else:
            positional.append(token)
        index += 1
    if flags.pop("namespace", None) != spec.namespace:
        raise DraftRejected("Display namespace does not match command_spec")
    if not set(flags) <= VERB_FLAGS[spec.subcommand]:
        raise DraftRejected("Flag is not accepted for this read-only subcommand")
    arguments = dict(spec.arguments)
    if spec.subcommand == "rollout":
        action = positional.pop(0) if positional else None
        if action not in {"status", "history"} or arguments.pop("action", None) != action:
            raise DraftRejected("Only read-only rollout status/history are accepted")
    if "output" in flags and flags["output"] not in {"json", "yaml", "wide", "name"}:
        raise DraftRejected("Unsupported output format")
    if flags != {key: _argument_value(key, value) for key, value in arguments.items()}:
        raise DraftRejected("Display arguments do not match command_spec")
    if not positional or len(positional) > 2:
        raise DraftRejected("A single admitted resource is required")
    resource = positional[0].split("/")
    if len(resource) > 2 or (len(resource) == 2 and len(positional) == 2):
        raise DraftRejected("Invalid resource target")
    if spec.subcommand == "logs" and len(resource) == 1:
        kind, name = "Pod", resource[0]
    else:
        kind = RESOURCE_ALIASES.get(resource[0].lower())
        name = resource[1] if len(resource) == 2 else (positional[1] if len(positional) == 2 else None)
    if kind is None or (spec.resource_kind and RESOURCE_ALIASES.get(spec.resource_kind.lower()) != kind):
        raise DraftRejected("Resource kind is not admitted or differs from command_spec")
    if name != spec.resource_name:
        raise DraftRejected("Resource name does not match command_spec")
    if spec.subcommand in {"logs", "top"} and kind != "Pod":
        raise DraftRejected("Only namespace-scoped Pod logs/top are admitted")
    if spec.subcommand == "rollout" and (kind not in {"Deployment", "DaemonSet", "StatefulSet"} or not name):
        raise DraftRejected("Rollout requires a named workload")
    return draft
