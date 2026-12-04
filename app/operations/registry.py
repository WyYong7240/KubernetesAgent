from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import re
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.policy.schemas import CommandSpec


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class OperationDefinition:
    operation_id: str
    title: str
    version: str
    subcommand: str
    allowed_paths: tuple[str, ...]
    recovery: str
    required_facts: tuple[str, ...]
    resource_kind: str = "Deployment"
    risk_floor: str = "medium"
    min_verification_window_seconds: int = 300
    max_replicas: int = 50
    max_increment: int = 5

    def public(self):
        return asdict(self)


REGISTRY = MappingProxyType({op.operation_id: op for op in (
    OperationDefinition("deployment.scale_up", "Deployment 扩容", "1.0.0", "scale",
        ("spec.replicas",), "conditional_compensation",
        ("uid", "resource_version", "replicas", "enrolled", "hpa_enabled", "pdb_disruptions_allowed")),
    OperationDefinition("deployment.restart", "Deployment 滚动重启", "1.0.0", "restart",
        ("spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt",), "manual_escalation",
        ("uid", "resource_version", "replicas", "enrolled", "deployment_strategy", "paused", "pdb_disruptions_allowed")),
    OperationDefinition("deployment.resources", "Deployment 容器资源调整", "1.0.0", "resources",
        ("spec.template.spec.containers[name].resources.requests.cpu", "spec.template.spec.containers[name].resources.requests.memory",
         "spec.template.spec.containers[name].resources.limits.cpu", "spec.template.spec.containers[name].resources.limits.memory"),
        "conditional_resource_compensation", ("uid", "resource_version", "containers", "hpa_enabled", "pdb_disruptions_allowed")),
    OperationDefinition("deployment.rollback", "Deployment 已验证 Revision 镜像回退", "1.0.0", "rollback",
        ("spec.template.spec.containers[name].image",), "manual_escalation",
        ("uid", "resource_version", "verified_revisions", "image_independent_hash", "pdb_disruptions_allowed"), risk_floor="high"),
)})
REGISTRY_VERSION = "pr12-operations-v2"


def registry_digest():
    return digest({"version": REGISTRY_VERSION, "operations": [REGISTRY[k].public() for k in sorted(REGISTRY)]})


def resolve(spec: CommandSpec) -> OperationDefinition:
    for op in REGISTRY.values():
        if spec.tool == "kubectl" and spec.resource_kind == op.resource_kind and spec.subcommand == op.subcommand:
            return op
    raise ValueError("Unsupported repair operation")


def check_operation(draft, facts, *, max_replicas=50, max_increment=5, rule=None):
    """Fixed action guards shared by planning and validation. Facts are collector-owned."""
    from app.policy.schemas import CommandSpec
    spec = draft.command_spec
    try:
        op = resolve(spec)
    except ValueError:
        return ["unsupported_change"]
    reasons = []
    required = spec.arguments.get("replicas") if op.subcommand == "scale" else facts.replicas
    if required is not None and not any(v.metric == "deployment_available_replicas"
        and v.operator in {">=", "=="} and v.threshold == required
        and v.window_seconds >= op.min_verification_window_seconds for v in draft.verification):
        reasons.append("workload_readiness_verification_required")
    if op.subcommand == "scale":
        desired = spec.arguments.get("replicas")
        if set(spec.arguments) != {"replicas"}:
            reasons.append("operation_arguments_invalid")
        if facts.hpa_enabled is True:
            reasons.append("hpa_managed")
        if facts.replicas is None or facts.replicas < 1:
            reasons.append("replica_snapshot_required")
        elif (type(desired) is not int or not facts.replicas < desired <=
              min(max_replicas, op.max_replicas, facts.replicas + min(max_increment, op.max_increment))):
            reasons.append("scale_up_bounds_exceeded")
        expected = (CommandSpec(subcommand="scale", namespace=facts.namespace, resource_kind="Deployment",
            resource_name=facts.name, arguments={"replicas": facts.replicas}) if type(facts.replicas) is int else None)
        if not draft.rollback or draft.rollback.command_spec != expected:
            reasons.append("rollback_mismatch")
        if draft.failure_action != "restore_replicas":
            reasons.append("scale_compensation_required")
    elif op.subcommand == "restart":
        if spec.arguments != {"action": "restart"}:
            reasons.append("operation_arguments_invalid")
        if facts.deployment_strategy != "RollingUpdate" or facts.paused is not False:
            reasons.append("restart_requires_active_rolling_update")
        if facts.pdb_disruptions_allowed is not None and facts.pdb_disruptions_allowed <= 0:
            reasons.append("pdb_blocks_restart")
        if not facts.replicas or facts.replicas < 2:
            reasons.append("restart_requires_multiple_replicas")
        if draft.rollback is not None or draft.failure_action != "escalate_manual":
            reasons.append("restart_requires_manual_escalation")
    elif op.subcommand in {"resources", "rollback"}:
        from app.operations.templates import baseline_resources, template_guards
        target = {"uid": facts.uid, "spec": {"containers": list(facts.containers)},
            "verified_revisions": list(facts.verified_revisions), "image_independent_hash": facts.image_independent_hash}
        try:
            template_guards(spec, target, rule)
            if op.subcommand == "resources":
                if facts.hpa_enabled is not False:
                    reasons.append("hpa_managed")
                expected = CommandSpec(subcommand="resources", namespace=facts.namespace,
                    resource_kind="Deployment", resource_name=facts.name,
                    arguments=baseline_resources(target, spec.arguments["container"]))
                if not draft.rollback or draft.rollback.command_spec != expected or draft.failure_action != "restore_resources":
                    reasons.append("resource_compensation_required")
            elif draft.rollback is not None or draft.failure_action != "escalate_manual":
                reasons.append("revision_requires_manual_escalation")
        except (ValueError, KeyError, TypeError) as exc:
            reasons.append(str(exc) if isinstance(exc, ValueError) else "template_snapshot_invalid")
        if facts.deployment_strategy != "RollingUpdate" or facts.paused is not False or not facts.replicas or facts.replicas < 2:
            reasons.append("template_change_requires_active_multiple_replicas")
        if facts.pdb_disruptions_allowed is None or facts.pdb_disruptions_allowed <= 0:
            reasons.append("pdb_blocks_template_change")
    else:
        reasons.append("unsupported_change")
    return reasons


def build_dry_run(spec: CommandSpec, target: dict, *, restart_at: datetime) -> dict:
    """Pure construction only: no transport, credentials, shell or execution entry point."""
    op = resolve(spec)
    label = r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?"
    if (not re.fullmatch(label, spec.namespace) or not spec.resource_name
        or not re.fullmatch(label + r"(?:\." + label + r")*", spec.resource_name)):
        raise ValueError("Invalid target name")
    if ((spec.resource_kind, spec.resource_name, spec.namespace) !=
        (target.get("kind"), target.get("name"), target.get("namespace"))
        or not target.get("uid") or not target.get("resource_version")):
        raise ValueError("Target identity must match the reviewed snapshot")
    if op.subcommand == "scale":
        replicas = spec.arguments.get("replicas")
        if set(spec.arguments) != {"replicas"} or type(replicas) is not int or not 1 <= replicas <= op.max_replicas:
            raise ValueError("Only bounded replica changes are supported")
        patch = {"replicas": replicas}
    elif op.subcommand == "restart":
        if spec.arguments != {"action": "restart"} or restart_at.tzinfo is None:
            raise ValueError("Restart requires fixed timestamp and no extra arguments")
        patch = {"template": {"metadata": {"annotations": {
            "kubectl.kubernetes.io/restartedAt": restart_at.isoformat()}}}}
    elif op.subcommand in {"resources", "rollback"}:
        from app.operations.templates import template_guards
        patch = template_guards(spec, target)
    else:
        raise ValueError("No dry-run builder for this operation")
    return {"method": "PATCH",
        "path": f"/apis/apps/v1/namespaces/{spec.namespace}/deployments/{spec.resource_name}",
        "content_type": ("application/strategic-merge-patch+json" if op.subcommand in {"resources", "rollback"}
                         else "application/merge-patch+json"),
        "query": {"dryRun": "All", "fieldValidation": "Strict"},
        "body": {"metadata": {"uid": target["uid"], "resourceVersion": target["resource_version"]}, "spec": patch}}
