from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from app.context.config import ContextSettings
from app.context.errors import AdmissionError
from app.models.api import FaultScope


# Read-only tools this control plane is willing to call. Anything else (node logs,
# projects, or future write tools) is rejected before an HTTP request is built.
ALLOWED_MCP_TOOLS = frozenset(
    {
        "events_list",
        "pods_get",
        "pods_list_in_namespace",
        "pods_log",
        "pods_top",
        "resources_get",
        "resources_list",
    }
)

# Namespace-scoped kinds accepted as a fault target or as a snapshot request.
ALLOWED_RESOURCE_KINDS = frozenset(
    {"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob", "Service", "Endpoints"}
)

API_VERSIONS = {
    "Pod": "v1",
    "Service": "v1",
    "Endpoints": "v1",
    "Deployment": "apps/v1",
    "ReplicaSet": "apps/v1",
    "StatefulSet": "apps/v1",
    "DaemonSet": "apps/v1",
    "Job": "batch/v1",
    "CronJob": "batch/v1",
}

WORKLOAD_KINDS = frozenset(
    {"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob"}
)


@dataclass(frozen=True, slots=True)
class TargetScope:
    cluster: str
    namespace: str
    kind: str
    name: str

    @property
    def api_version(self) -> str:
        return API_VERSIONS[self.kind]


def require_tool(tool: str) -> str:
    if tool not in ALLOWED_MCP_TOOLS:
        raise AdmissionError("mcp_tool_not_admitted")
    return tool


def require_kind(kind: str) -> str:
    if kind not in ALLOWED_RESOURCE_KINDS:
        raise AdmissionError("resource_kind_not_admitted")
    return kind


def api_version_for(kind: str) -> str:
    require_kind(kind)
    return API_VERSIONS[kind]


def resolve_target(payloads: tuple[dict[str, object], ...], settings: ContextSettings) -> TargetScope:
    """Pick the earlier event's scope and refuse anything outside the operator's allowlist."""
    if not payloads:
        raise AdmissionError("root_cause_event_missing")
    raw_scope = payloads[0].get("scope")
    if not isinstance(raw_scope, dict):
        raise AdmissionError("scope_missing")
    try:
        scope = FaultScope.model_validate(raw_scope)
    except ValidationError:
        raise AdmissionError("scope_invalid") from None

    if not settings.cluster_id or scope.cluster != settings.cluster_id:
        raise AdmissionError("scope_cluster_not_admitted")
    if not settings.namespace_allowed(scope.namespace):
        raise AdmissionError("scope_namespace_not_admitted")
    if scope.workload is None:
        raise AdmissionError("scope_workload_missing")
    kind = scope.workload.kind
    if kind not in WORKLOAD_KINDS:
        raise AdmissionError("scope_workload_kind_not_admitted")
    return TargetScope(cluster=scope.cluster, namespace=scope.namespace or "", kind=kind, name=scope.workload.name)
