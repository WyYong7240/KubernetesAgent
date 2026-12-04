"""Strict deployment-owned policy snapshots; files can narrow reviewed capabilities only."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.context.config import ContextSettings, _namespaces
from app.core.config import PROJECT_ROOT
from app.operations.registry import REGISTRY, digest, registry_digest, resolve

BINDING_SCHEMA = "pr8-operations-1"
STATIC_POLICY_VERSION = "pr8-static-1"


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    enabled: bool = True
    max_replicas: int = Field(default=50, ge=1, le=50)
    max_increment: int = Field(default=5, ge=1, le=5)


class ResourceRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    enabled: bool = False
    max_requests_cpu: int = Field(default=250, ge=10, le=250)
    max_requests_memory: int = Field(default=128, ge=16, le=128)
    max_limits_cpu: int = Field(default=500, ge=10, le=500)
    max_limits_memory: int = Field(default=256, ge=16, le=256)


class RevisionRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    enabled: bool = False


class OperationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    schema_version: Literal[1] = 1
    policy_version: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    cluster_ids: tuple[str, ...]
    namespaces: tuple[str, ...]
    scale_up: Rule = Field(default_factory=Rule)
    restart: Rule = Field(default_factory=Rule)
    resources: ResourceRule = Field(default_factory=ResourceRule)
    rollback: RevisionRule = Field(default_factory=RevisionRule)
    execution_enabled: Literal[False] = False

    @field_validator("cluster_ids", "namespaces", mode="before")
    @classmethod
    def arrays(cls, value):
        if not isinstance(value, (list, tuple)) or any(type(v) is not str for v in value):
            raise ValueError("Scope must be an array of strings")
        if len(value) > 20 or len(set(value)) != len(value) or any(not v or len(v) > 128 or v.strip() != v or "*" in v for v in value):
            raise ValueError("Scope must be explicit, unique and bounded")
        return tuple(value)

    @field_validator("namespaces")
    @classmethod
    def valid_namespaces(cls, value):
        if _namespaces(",".join(value)) != value:
            raise ValueError("Each entry must be one namespace")
        return value

    @field_validator("schema_version", "execution_enabled", mode="before")
    @classmethod
    def exact_literals(cls, value, info):
        if type(value) is not (int if info.field_name == "schema_version" else bool):
            raise ValueError("Literal types must match exactly")
        return value

    @model_validator(mode="after")
    def restart_limits(self):
        if self.restart.max_increment != 5 or self.restart.max_replicas != 50:
            raise ValueError("Replica limits apply to scale_up only")
        return self

    @property
    def policy_digest(self):
        return digest(self.model_dump(mode="json"))

    def rule(self, operation_id):
        rules = {"deployment.scale_up": self.scale_up, "deployment.restart": self.restart,
                 "deployment.resources": self.resources, "deployment.rollback": self.rollback}
        if operation_id not in REGISTRY or operation_id not in rules:
            raise ValueError("Unknown operation")
        return rules[operation_id]

    def permits(self, cluster, namespace, operation_id):
        return cluster in self.cluster_ids and namespace in self.namespaces and self.rule(operation_id).enabled


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate operation policy key")
        result[key] = value
    return result


def parse_policy(raw: str) -> OperationPolicy:
    if len(raw.encode("utf-8")) > 65536:
        raise ValueError("Operation policy exceeds 64 KiB")
    def reject_constant(_):
        raise ValueError("Non-finite policy number")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=reject_constant)
    except RecursionError:
        raise ValueError("Operation policy is nested too deeply") from None
    return OperationPolicy.model_validate(value)


def load_policy(settings: ContextSettings | None = None) -> OperationPolicy:
    values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
    path = values.get("OPERATION_POLICY_FILE")
    if path:
        source = Path(path)
        if not source.is_absolute():
            source = PROJECT_ROOT / source
        try:
            with source.open("r", encoding="utf-8") as stream:
                raw = stream.read(65537)
        except OSError:
            raise ValueError("Operation policy file cannot be read") from None
        return parse_policy(raw)
    config = settings or ContextSettings.from_environment()
    return OperationPolicy(policy_version="pr8-default-v1", cluster_ids=(config.cluster_id,) if config.cluster_id else (),
        namespaces=tuple(config.allowed_namespaces))


def operation_binding(spec, policy):
    op = resolve(spec)
    return {"schema": BINDING_SCHEMA, "static_policy_version": STATIC_POLICY_VERSION,
        "registry_digest": registry_digest(),
        "operation_id": op.operation_id, "operation_version": op.version,
        "operation_digest": digest(op.public()), "policy_version": policy.policy_version,
        "policy_digest": policy.policy_digest, "risk_floor": op.risk_floor,
        "recovery": op.recovery, "min_verification_window_seconds": op.min_verification_window_seconds}


def binding_current(binding, spec, *, cluster, settings=None, policy=None):
    policy = policy or load_policy(settings)
    return (binding == operation_binding(spec, policy)
        and policy.permits(cluster, spec.namespace, resolve(spec).operation_id))
