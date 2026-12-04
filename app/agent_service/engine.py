from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.agent_gateway.contracts import AnalysisRequest, AnalysisResult


class DiagnosisEngine(Protocol):
    """Deterministic boundary between the run queue and the LLM/graph implementation."""

    name: str

    async def run(
        self, request: AnalysisRequest, *, session_id: UUID | None = None
    ) -> AnalysisResult: ...


class MockDiagnosisEngine:
    """Deterministic stand-in used until PR5 wires the real model provider.

    It never calls a model and never invents causes: the result is labelled
    ``simulated`` so it cannot be mistaken for a real diagnosis, and it produces no
    command drafts. Real ReAct/planning replaces this engine behind the same protocol.
    """

    name = "mock-deterministic"

    async def run(
        self, request: AnalysisRequest, *, session_id: UUID | None = None
    ) -> AnalysisResult:
        snapshot: dict[str, Any] = dict(request.context_snapshot)
        target = snapshot.get("target") or {}
        pods = snapshot.get("pods") or {}
        events = snapshot.get("events") or {}
        metrics = snapshot.get("metrics") or {}
        evidence = snapshot.get("evidence") or []
        references = [item.get("id") for item in evidence if isinstance(item, dict) and item.get("id")]
        pod_items = [item for item in pods.get("items") or [] if isinstance(item, dict)]
        not_ready = sum(1 for item in pod_items if str(item.get("ready", "")).split("/")[0] != str(item.get("ready", "")).split("/")[-1])
        metric_status = [
            {"name": query.get("name"), "status": query.get("status")}
            for query in metrics.get("queries") or []
            if isinstance(query, dict)
        ]
        missing = list(snapshot.get("missing") or [])
        diagnosis = {
            "engine": self.name,
            "simulated": True,
            "model": None,
            "summary": (
                f"模拟分析：{request.authorized_scope.namespace} 中 "
                f"{target.get('kind')}/{target.get('name')}，共 {pods.get('count', 0)} 个 Pod、"
                f"{events.get('count', 0)} 条事件、{len(references)} 项证据。未调用任何模型。"
            ),
            "observations": {
                "target_uid": target.get("uid"),
                "target_resource_version": target.get("resource_version"),
                "pods": pods.get("count", 0),
                "pods_not_ready": not_ready,
                "events": events.get("count", 0),
                "metric_groups": metric_status,
                "missing_sources": missing,
            },
            "hypotheses": [],
            "missing_information": missing,
            "disclaimer": "Mock engine output; root cause and commands are not inferred.",
        }
        return AnalysisResult(
            output_version=1,
            diagnosis=diagnosis,
            command_drafts=[],
            evidence_refs=[str(item) for item in references[:20]],
        )
