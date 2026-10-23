"""LangGraph diagnosis graph with a deterministic recorded model (no external LLM)."""

from uuid import uuid4
from contextlib import asynccontextmanager
import json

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


async def test_compact_snapshot_keeps_bounded_logs_and_diagnostic_evidence():
    snapshot = {
        "target": {"kind": "Deployment", "name": "api"},
        "pods": {"count": 40, "items": [{"name": f"pod-{index}"} for index in range(40)]},
        "events": {"count": 3, "items": [{"reason": "Backoff"}]},
        "metrics": {"queries": [{"name": "pod_ready", "status": "ok", "series": [{"value": "1"}] * 10}]},
        "logs": [{"text": "x" * 1000}],
        "evidence": [{"id": f"ev-{index}", "source": "k8s_mcp", "operation": "resources_get", "status": "ok"} for index in range(40)],
        "missing": ["trace"],
        "source_event": {"root_cause": {"summary": "connection pool exhausted"}},
    }
    compact = compact_snapshot(snapshot)
    assert compact["logs"][0]["text"] == "x" * 1000
    assert compact["source_event"]["root_cause"]["summary"] == "connection pool exhausted"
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


async def test_engine_resumes_interrupted_run_and_reuses_completed_checkpoint():
    class CountingModel(RecordedDiagnosisModel):
        calls = 0

        async def diagnose(self, snapshot):
            self.calls += 1
            return await super().diagnose(snapshot)

    model, saver, request, session_id = CountingModel(), MemorySaver(), make_request(), uuid4()
    config = {"configurable": {"thread_id": f"{session_id}:{request.run_id}"}}
    await build_graph(model, saver, interrupt_before=["plan"]).ainvoke(
        {"request": request.model_dump(mode="json"), "snapshot": request.context_snapshot}, config=config)

    @asynccontextmanager
    async def factory():
        yield saver

    engine = LangGraphDiagnosisEngine(model, checkpointer_factory=factory)
    first = await engine.run(request, session_id=session_id)
    second = await engine.run(request, session_id=session_id)
    assert model.calls == 1
    assert first == second
    changed = make_request(work_order_id=request.work_order_id, run_id=request.run_id, supplementary_inputs=[{"note": "different input"}])
    with pytest.raises(ValueError, match="Checkpoint input"):
        await engine.run(changed, session_id=session_id)


async def test_compaction_prioritizes_target_and_retains_redacted_logs_and_trend():
    snapshot = {
        "target": {"name": "api"},
        "pods": {"items": [{"name": f"other-{i}"} for i in range(20)] + [{"name": "api-1", "target_match": True}]},
        "logs": [{"pod": "api-1", "text": "password=hunter2\nERROR connection pool exhausted"}],
        "metrics": {"queries": [{"name": "restarts", "series": [{"labels": {"pod": f"other-{i}"}} for i in range(10)] + [{"labels": {"pod": "api-1"}, "value": 17}]}],
                    "range": {"points": [[i, i * 2] for i in range(100)]}},
    }
    result = compact_snapshot(snapshot)
    assert result["pods"]["items"][0]["name"] == "api-1"
    assert result["metrics"]["queries"][0]["series"][0]["value"] == 17
    assert result["metrics"]["range"]["points"][-1] == [99, 198]
    assert "hunter2" not in json.dumps(result)
    assert "connection pool exhausted" in result["logs"][0]["text"]
    assert "[REDACTED]" in result["logs"][0]["text"]


async def test_compact_prompt_has_a_total_budget():
    result = compact_snapshot({"target": {str(i): ["x" * 9000] * 40 for i in range(40)}})
    assert len(json.dumps(result, ensure_ascii=False)) < 32_000
    assert result["prompt_truncated"] is True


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
