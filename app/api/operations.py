"""Authenticated catalog and admin draft validation. No runtime policy mutation endpoint."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.context.config import ContextSettings
from app.operations.policy import load_policy, parse_policy
from app.operations.registry import REGISTRY, REGISTRY_VERSION, registry_digest
from app.validation.config import scope_allowed
from app.execution.config import ExecutionSettings

router = APIRouter(prefix="/api/v1", tags=["operations"])


def administrator(request: Request):
    if "admin" not in request.state.principal.roles:
        raise HTTPException(403, "Administrator role required.")


def effective_scope(policy, identity):
    config = ContextSettings.from_environment()
    return {"cluster": config.cluster_id if config.cluster_id in policy.cluster_ids
        and (identity.development or identity.cluster == config.cluster_id) else None,
        "namespaces": sorted(ns for ns in policy.namespaces if config.namespace_allowed(ns)
            and scope_allowed(config.cluster_id, ns)
            and (identity.development or (identity.cluster == config.cluster_id and ns in identity.namespaces)))}


@router.get("/operations")
async def catalog(request: Request):
    try:
        policy = load_policy()
        execution = ExecutionSettings.from_environment()
    except ValueError:
        raise HTTPException(503, "Operation policy is unavailable or invalid.") from None
    identity = request.state.principal
    scope = effective_scope(policy, identity)
    if scope["cluster"] is None:
        scope["namespaces"] = []
    execution_available = bool(execution.enabled and execution.cluster == scope["cluster"]
        and set(execution.namespaces) & set(scope["namespaces"]) and execution.targets)
    return {"registry_version": REGISTRY_VERSION, "registry_digest": registry_digest(),
        "policy_version": policy.policy_version, "policy_digest": policy.policy_digest,
        "validation_scope": scope, "execution_enabled": execution_available,
        "execution_targets": list(execution.targets) if execution_available else [],
        "policy_edit_mode": "draft_export" if "admin" in identity.roles else "read_only",
        "policy_draft": policy.model_dump(mode="json") if "admin" in identity.roles else None,
        "items": [{**op.public(), "enabled": policy.rule(op.operation_id).enabled,
            "limits": policy.rule(op.operation_id).model_dump(),
            "write_route": "CONTROLLED_EXECUTOR" if execution_available and policy.rule(op.operation_id).enabled else "UNAVAILABLE",
            "validation_available_in_scope": bool(scope["cluster"] and scope["namespaces"]
                and policy.rule(op.operation_id).enabled)} for op in REGISTRY.values()]}


class PolicyPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_text: str = Field(max_length=65536)


@router.post("/operation-policy/preview", dependencies=[Depends(administrator)])
async def preview(payload: PolicyPreview, request: Request):
    try:
        policy = parse_policy(payload.policy_text)
    except ValueError:
        raise HTTPException(422, "Invalid policy: use known fields, strict types, explicit scopes and bounded limits.") from None
    scope = effective_scope(policy, request.state.principal)
    if scope["cluster"] is None:
        scope["namespaces"] = []
    return {"valid": True, "applied": False, "execution_enabled": False,
        "policy_digest": policy.policy_digest, "policy": policy.model_dump(mode="json"),
        "validation_scope": scope,
        "notice": "Draft only. Export, review and deploy as OPERATION_POLICY_FILE; existing bindings will expire."}
