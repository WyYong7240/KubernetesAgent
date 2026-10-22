"""Scope, tool and resource-kind admission for PR4 read-only collection."""

from datetime import UTC, datetime

import pytest

from app.context.admission import (
    ALLOWED_MCP_TOOLS,
    api_version_for,
    require_tool,
    resolve_target,
)
from app.context.config import ContextSettings
from app.context.errors import AdmissionError
from app.models.api import RootCauseEventCreate


def settings(**overrides):
    values = {
        "mcp_url": "https://mcp.example/mcp",
        "prometheus_url": "https://prom.example",
        "cluster_id": "cluster-test",
        "allowed_namespaces": ("social-network",),
    }
    values.update(overrides)
    return ContextSettings(**values)


def event(scope: dict) -> RootCauseEventCreate:
    return RootCauseEventCreate(
        source="dagger",
        external_event_id="evt-1",
        occurred_at=datetime(2026, 10, 21, tzinfo=UTC),
        scope=scope,
        root_cause={"summary": "pool exhausted"},
        automation_mode="auto_triage",
    )


def payloads(scope: dict) -> tuple[dict, ...]:
    return (event(scope).model_dump(mode="json"),)


def test_resolve_target_admits_configured_namespace():
    scope = resolve_target(
        payloads({"cluster": "cluster-test", "namespace": "social-network", "workload": {"kind": "Deployment", "name": "api"}}),
        settings(),
    )
    assert scope.cluster == "cluster-test"
    assert scope.namespace == "social-network"
    assert scope.api_version == "apps/v1"


def test_other_cluster_is_rejected():
    with pytest.raises(AdmissionError) as error:
        resolve_target(
            payloads({"cluster": "prod-other", "namespace": "social-network", "workload": {"kind": "Pod", "name": "x"}}),
            settings(),
        )
    assert error.value.code == "scope_cluster_not_admitted"


def test_namespace_outside_allowlist_is_rejected():
    with pytest.raises(AdmissionError) as error:
        resolve_target(
            payloads({"cluster": "cluster-test", "namespace": "kube-system", "workload": {"kind": "Pod", "name": "x"}}),
            settings(),
        )
    assert error.value.code == "scope_namespace_not_admitted"


def test_missing_workload_and_kind_are_rejected():
    with pytest.raises(AdmissionError) as error:
        resolve_target(payloads({"cluster": "cluster-test", "namespace": "social-network"}), settings())
    assert error.value.code == "scope_workload_missing"

    with pytest.raises(AdmissionError) as error:
        resolve_target(
            payloads({"cluster": "cluster-test", "namespace": "social-network", "workload": {"kind": "Secret", "name": "x"}}),
            settings(),
        )
    assert error.value.code == "scope_workload_kind_not_admitted"


def test_empty_event_list_has_bounded_code():
    with pytest.raises(AdmissionError) as error:
        resolve_target((), settings())
    assert error.value.code == "root_cause_event_missing"


def test_tool_allowlist_rejects_node_and_write_tools():
    assert "pods_log" in ALLOWED_MCP_TOOLS
    assert require_tool("resources_get") == "resources_get"
    for tool in ("nodes_log", "nodes_top", "projects_list", "pods_delete", "kubectl_apply"):
        with pytest.raises(AdmissionError) as error:
            require_tool(tool)
        assert error.value.code == "mcp_tool_not_admitted"


def test_resource_kind_whitelist_blocks_secrets():
    assert api_version_for("Deployment") == "apps/v1"
    assert api_version_for("Pod") == "v1"
    for kind in ("Secret", "ConfigMap", "Role", "ClusterRole"):
        with pytest.raises(AdmissionError):
            api_version_for(kind)
