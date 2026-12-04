from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from app.agent_gateway.contracts import AnalysisRequest, AnalysisResult
from app.agent_service.errors import EvidenceReferenceError
from app.agent_service.model import DiagnosisModel
from app.agent_service.schemas import CommandDraft, DiagnosisOutput, validate_draft


class GraphState(TypedDict, total=False):
    """Checkpoint-friendly state: only JSON-serializable values are stored."""

    request: dict[str, Any]
    snapshot: dict[str, Any]
    diagnosis: dict[str, Any]
    drafts: list[dict[str, Any]]
    candidates: list[dict[str, Any]]


def build_graph(
    model: DiagnosisModel,
    checkpointer: Any | None = None,
    *,
    interrupt_before: list[str] | None = None,
):
    """Deterministic graph: evidence -> diagnosis -> read-only drafts -> end.

    The model never chooses tools; it only fills strict schemas. Drafts that
    violate the read-only display contract abort the run instead of being stored.
    """

    async def diagnose_node(state: GraphState) -> dict[str, Any]:
        diagnosis = await model.diagnose(state["snapshot"])
        return {"diagnosis": diagnosis.model_dump(mode="json")}

    async def plan_node(state: GraphState) -> dict[str, Any]:
        diagnosis = DiagnosisOutput.model_validate(state["diagnosis"])
        plan = await model.plan(state["snapshot"], diagnosis)
        namespace = (state["request"].get("authorized_scope") or {}).get("namespace")
        drafts = [validate_draft(draft, namespace=namespace).model_dump(mode="json") for draft in plan.drafts]
        # Candidate plans are untrusted. Their acceptance is decided independently
        # by the control plane; rejected candidates remain visible for review.
        return {"drafts": drafts, "candidates": [p.model_dump(mode="json") for p in plan.candidates]}

    async def finalize_node(state: GraphState) -> dict[str, Any]:
        diagnosis = DiagnosisOutput.model_validate(state["diagnosis"])
        drafts = state.get("drafts") or []
        allowed_ids = {
            item.get("id")
            for item in state["snapshot"].get("evidence") or []
            if isinstance(item, dict) and item.get("id")
        }
        cited = [ref for hypothesis in diagnosis.hypotheses for ref in hypothesis.evidence_refs]
        cited += [ref for draft in drafts for ref in draft.get("evidence_refs") or []]
        unknown = [ref for ref in cited if ref not in allowed_ids]
        if unknown:
            raise EvidenceReferenceError("diagnosis or draft cites evidence outside the snapshot")
        return {}

    builder: StateGraph = StateGraph(GraphState)
    builder.add_node("diagnose", diagnose_node)
    builder.add_node("plan", plan_node)
    builder.add_node("finalize", finalize_node)
    builder.add_edge(START, "diagnose")
    builder.add_conditional_edges("diagnose", lambda state: "finalize" if state["request"].get("task_type") == "discussion" else "plan")
    builder.add_edge("plan", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)


class LangGraphDiagnosisEngine:
    name = "langgraph"

    def __init__(
        self,
        model: DiagnosisModel,
        *,
        checkpointer_factory: Callable[[], Any] | None = None,
    ):
        self.model = model
        self._checkpointer_factory = checkpointer_factory

    async def run(
        self, request: AnalysisRequest, *, session_id: UUID | None = None
    ) -> AnalysisResult:
        snapshot: dict[str, Any] = dict(request.context_snapshot)
        if request.supplementary_inputs:
            snapshot["supplementary_inputs"] = request.supplementary_inputs
        state: GraphState = {
            "request": request.model_dump(mode="json"),
            "snapshot": snapshot,
        }
        # One Run keeps one checkpoint thread so a recovered run resumes its state.
        thread_id = f"{session_id or request.work_order_id}:{request.run_id}"
        if self._checkpointer_factory is None:
            final = await build_graph(self.model).ainvoke(state)
        else:
            async with self._checkpointer_factory() as saver:
                graph = build_graph(self.model, saver)
                config = {"configurable": {"thread_id": thread_id}}
                checkpoint = await graph.aget_state(config)
                if checkpoint.values:
                    if checkpoint.values.get("request") != state["request"]:
                        raise ValueError("Checkpoint input does not match this Run")
                    if checkpoint.next:
                        final = await graph.ainvoke(None, config=config)
                    else:
                        # A crash after END but before result commit must not call
                        # the model again or create another logical analysis.
                        final = checkpoint.values
                else:
                    final = await graph.ainvoke(state, config=config)

        diagnosis = DiagnosisOutput.model_validate(final.get("diagnosis")).model_dump(mode="json")
        diagnosis.update(
            {
                "engine": self.name,
                "model": self.model.name,
                "prompt_version": self.model.prompt_version,
                "simulated": self.model.simulated,
            }
        )
        # Completed checkpoints may predate the current validator; never bypass
        # today's display-only safety contract just because END was persisted.
        drafts = [
            validate_draft(CommandDraft.model_validate(item), namespace=request.authorized_scope.namespace).model_dump(mode="json")
            for item in final.get("drafts") or []
        ]
        evidence_ids = [
            item.get("id")
            for item in snapshot.get("evidence") or []
            if isinstance(item, dict) and item.get("id")
        ]
        draft_refs = [ref for draft in drafts for ref in draft.get("evidence_refs") or []]
        references = list(dict.fromkeys([*evidence_ids[:20], *draft_refs]))[:30]
        return AnalysisResult(
            schema_version="2.0",
            output_version=1,
            diagnosis=diagnosis,
            command_drafts=drafts,
            evidence_refs=references,
            plan_candidates=final.get("candidates") or [],
        )


def postgres_checkpointer(dsn: str, *, setup: bool = True) -> Callable[[], Any]:
    """Async context manager factory for the PostgreSQL checkpointer.

    ``setup()`` is idempotent; it creates the checkpoint tables in the connection's
    schema, so tests can point it at an isolated schema.
    """

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
            if setup:
                await saver.setup()
            else:
                from app.security.database import validate_checkpoint_connection
                await validate_checkpoint_connection(saver.conn)
            yield saver

    return factory
