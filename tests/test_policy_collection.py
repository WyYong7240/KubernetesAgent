"""Safety facts must come from complete read-only adapter responses."""
import json

import pytest

from app.context.mcp import McpResult, McpToolRejected
from test_context_collector import FakeMcp, FakePrometheus, collector, claim, responses


def hpa():
    return {"kind": "HorizontalPodAutoscaler", "metadata": {"name": "autoscale", "namespace": "social-network"},
            "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "compose-post-service"}}}


def pdb(selector=None, observed=2):
    return {"kind": "PodDisruptionBudget", "metadata": {"name": "budget", "namespace": "social-network", "generation": 2},
            "spec": {"selector": selector if selector is not None else {"matchLabels": {"service": "compose-post-service"}}},
            "status": {"observedGeneration": observed, "disruptionsAllowed": 0}}


async def test_successful_empty_mcp_lists_are_distinct_from_failed_lists():
    result = await collector(FakeMcp(responses(hpa_list="", pdb_list="")), FakePrometheus()).collect(claim())
    assert result.payload["policy_facts"]["hpa_enabled"] is False
    assert result.payload["policy_facts"]["pdb_disruptions_allowed"] == 1
    failed = await collector(FakeMcp(responses(), errors={"resources_list": McpToolRejected("forbidden")}), FakePrometheus()).collect(claim())
    assert failed.payload["policy_facts"]["hpa_enabled"] is None
    assert failed.completeness.value == "partial"


async def test_hpa_and_matching_pdb_are_collected():
    result = await collector(FakeMcp(responses(hpa_list=json.dumps({"items": [hpa()]}),
                                            pdb_list=json.dumps({"items": [pdb()]}))), FakePrometheus()).collect(claim())
    assert result.payload["policy_facts"]["hpa_enabled"] is True
    assert result.payload["policy_facts"]["pdb_disruptions_allowed"] == 0
    for selector in ({}, {"matchLabels": {}}, {"matchExpressions": []}):
        result = await collector(FakeMcp(responses(pdb_list=json.dumps({"items": [pdb(selector)]}))), FakePrometheus()).collect(claim())
        assert result.payload["policy_facts"]["pdb_disruptions_allowed"] == 0


@pytest.mark.parametrize("document", [
    {"metadata": {"continue": "next-page"}, "items": []},
    {"items": [{"metadata": {"namespace": "other"}}]},
    {"items": [{"metadata": {"namespace": "social-network"}, "spec": {"scaleTargetRef": {}}}]},
])
async def test_partial_or_malformed_hpa_never_means_no_hpa(document):
    result = await collector(FakeMcp(responses(hpa_list=json.dumps(document))), FakePrometheus()).collect(claim())
    assert result.payload["policy_facts"]["hpa_enabled"] is None
    assert "policy_safety_unknown" in result.payload["missing"]


@pytest.mark.parametrize("item", [pdb(observed=1), pdb({"matchExpressions": [{"key": "app", "operator": "Unknown"}]}),
                                       pdb({"unknown": "selector"})])
async def test_stale_pdb_or_unrecognized_selector_is_unknown(item):
    result = await collector(FakeMcp(responses(pdb_list=json.dumps({"items": [item]}))), FakePrometheus()).collect(claim())
    assert result.payload["policy_facts"]["pdb_disruptions_allowed"] is None


async def test_table_list_resolves_each_object_and_truncation_is_rejected():
    class TableMcp(FakeMcp):
        async def call_tool(self, name, arguments=None):
            if name == "resources_get" and arguments.get("kind") == "HorizontalPodAutoscaler":
                self.calls.append((name, arguments))
                return McpResult(json.dumps(hpa()), False)
            return await super().call_tool(name, arguments)
    mcp = TableMcp(responses(hpa_list="NAMESPACE APIVERSION KIND NAME\nsocial-network autoscaling/v2 HorizontalPodAutoscaler autoscale\n"))
    outcome = await collector(mcp, FakePrometheus()).collect(claim())
    assert outcome.payload["policy_facts"]["hpa_enabled"] is True
    assert any(args.get("name") == "autoscale" for _, args in mcp.calls)
    class TruncatedMcp(FakeMcp):
        async def call_tool(self, name, arguments=None):
            if name == "resources_list":
                return McpResult("items: []", False, truncated=True)
            return await super().call_tool(name, arguments)
    outcome = await collector(TruncatedMcp(responses()), FakePrometheus()).collect(claim())
    assert outcome.payload["policy_facts"]["hpa_enabled"] is None
    assert outcome.payload["policy_facts"]["pdb_disruptions_allowed"] is None
