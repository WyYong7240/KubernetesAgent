"""LangGraph diagnosis graph with a deterministic recorded model (no external LLM)."""

from uuid import uuid4

import pytest

from app.agent_service.graph import LangGraphDiagnosisEngine
from app.agent_service.model import RecordedDiagnosisModel, compact_snapshot
from app.agent_service.schemas import CommandDraft, CommandSpec, PlanOutput
from test_agent_service_api import make_request


async def test_recorded_model_runs_through_the_graph():
    engine = LangGraphDiagnosisEngine(RecordedDiagnosisModel())
    result = await engine.run(make_request(), session_id=uuid4())

    assert result.output_version == 1
    assert result.diagnosis["engine"] == "langgraph"
    assert result.diagnosis["model"] == "recorded-deterministic"
    assert result.diagnosis["simulated"] is True
    assert result.command_drafts == []
    assert "ev-1" in result.evidence_refs


async def test_write_draft_is_rejected_before_persisting():
    class WriteDraftModel(RecordedDiagnosisModel):
        async def plan(self, snapshot, diagnosis):
            return PlanOutput(
                drafts=[
                    CommandDraft(
                        display_command="kubectl delete pod x",
                        command_spec=CommandSpec(subcommand="delete", namespace="social-network"),
                        risk_level="high",
                        rationale="not allowed",
                    )
                ]
            )

    with pytest.raises(ValueError, match="read-only"):
        await LangGraphDiagnosisEngine(WriteDraftModel()).run(make_request())


async def test_compact_snapshot_drops_raw_logs_and_bounds_items():
    snapshot = {
        "target": {"kind": "Deployment", "name": "api"},
        "pods": {"count": 40, "items": [{"name": f"pod-{index}"} for index in range(40)]},
        "events": {"count": 3, "items": [{"reason": "Backoff"}]},
        "metrics": {"queries": [{"name": "pod_ready", "status": "ok", "series": [{"value": "1"}] * 10}]},
        "logs": [{"text": "x" * 1000}],
        "evidence": [{"id": f"ev-{index}", "source": "k8s_mcp", "operation": "resources_get", "status": "ok"} for index in range(40)],
        "missing": ["trace"],
    }
    compact = compact_snapshot(snapshot)
    assert "logs" not in compact
    assert len(compact["pods"]["items"]) == 10
    assert len(compact["evidence"]) == 30
    assert len(compact["metrics"]["queries"][0]["series"]) == 5
    assert compact["missing"] == ["trace"]
