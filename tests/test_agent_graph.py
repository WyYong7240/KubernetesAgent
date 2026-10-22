"""LangGraph diagnosis graph with a deterministic recorded model (no external LLM)."""

from uuid import uuid4

import pytest

from langgraph.checkpoint.memory import MemorySaver

from app.agent_service.errors import DiagnosisModelError, EvidenceReferenceError
from app.agent_service.graph import LangGraphDiagnosisEngine, build_graph
from app.agent_service.model import RecordedDiagnosisModel, compact_snapshot, invoke_with_repair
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

async def test_checkpoint_resume_does_not_repeat_diagnosis():
    class CountingModel(RecordedDiagnosisModel):
        def __init__(self):
            self.calls = 0

        async def diagnose(self, snapshot):
            self.calls += 1
            return await super().diagnose(snapshot)

    model = CountingModel()
    graph = build_graph(model, MemorySaver(), interrupt_before=["plan"])
    state = {"request": {}, "snapshot": make_request().context_snapshot}
    config = {"configurable": {"thread_id": "session:run"}}

    interrupted = await graph.ainvoke(state, config=config)
    assert model.calls == 1
    assert interrupted.get("diagnosis")

    resumed = await graph.ainvoke(None, config=config)
    assert model.calls == 1
    assert resumed.get("diagnosis") == interrupted.get("diagnosis")
    assert resumed.get("drafts") == []


async def test_draft_with_unknown_evidence_is_rejected():
    from app.agent_service.schemas import CommandDraft, CommandSpec

    class HallucinatingModel(RecordedDiagnosisModel):
        async def plan(self, snapshot, diagnosis):
            return PlanOutput(
                drafts=[
                    CommandDraft(
                        display_command="kubectl get pods -n social-network",
                        command_spec=CommandSpec(subcommand="get", namespace="social-network"),
                        risk_level="low",
                        rationale="inspect",
                        evidence_refs=["ev-999"],
                    )
                ]
            )

    with pytest.raises(EvidenceReferenceError):
        await LangGraphDiagnosisEngine(HallucinatingModel()).run(make_request())


async def test_structured_output_repair_is_bounded():
    attempts = []

    async def flaky(messages):
        attempts.append(messages)
        if len(attempts) == 1:
            raise ValueError("invalid schema")
        return "ok"

    assert await invoke_with_repair(flaky, []) == "ok"
    assert len(attempts) == 2

    async def broken(messages):
        raise ValueError("still invalid")

    with pytest.raises(DiagnosisModelError) as error:
        await invoke_with_repair(broken, [])
    assert error.value.code == "model_output_invalid"

    async def timing_out(messages):
        raise TimeoutError("slow")

    with pytest.raises(DiagnosisModelError) as error:
        await invoke_with_repair(timing_out, [])
    assert error.value.code == "model_timeout"
