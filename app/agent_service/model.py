from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Protocol

from app.agent_service.config import AgentServiceSettings
from app.agent_service.errors import DiagnosisModelError
from app.agent_service.schemas import DiagnosisOutput, PlanOutput


PROMPT_VERSION = "pr5-1"
REPAIR_INSTRUCTION = "上一次输出不符合约定 schema，请严格按 schema 重新输出，不要新增字段或解释。"


def _is_timeout(error: BaseException) -> bool:
    return isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower()


async def invoke_with_repair(
    invoke: Callable[[list[dict[str, str]]], Awaitable[Any]], messages: list[dict[str, str]]
) -> Any:
    """One bounded repair attempt for invalid structured output; never unbounded retries."""
    try:
        return await invoke(messages)
    except Exception as error:  # noqa: BLE001 - classified below
        if _is_timeout(error):
            raise DiagnosisModelError("model_timeout") from error
    repair_messages = [*messages, {"role": "user", "content": REPAIR_INSTRUCTION}]
    try:
        return await invoke(repair_messages)
    except Exception as error:  # noqa: BLE001
        if _is_timeout(error):
            raise DiagnosisModelError("model_timeout") from error
        raise DiagnosisModelError("model_output_invalid") from error


class DiagnosisModel(Protocol):
    """Structured-output boundary; models never choose tools or perform actions."""

    name: str
    prompt_version: str
    simulated: bool

    async def diagnose(self, snapshot: dict[str, Any]) -> DiagnosisOutput: ...

    async def plan(self, snapshot: dict[str, Any], diagnosis: DiagnosisOutput) -> PlanOutput: ...


def compact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Keep the prompt bounded: counts, target facts and evidence refs, not raw logs."""
    evidence = snapshot.get("evidence") or []
    refs = [
        {"id": item.get("id"), "source": item.get("source"), "operation": item.get("operation"), "status": item.get("status")}
        for item in evidence
        if isinstance(item, dict)
    ]
    return {
        "scope": snapshot.get("scope"),
        "target": snapshot.get("target"),
        "pods": {
            "count": (snapshot.get("pods") or {}).get("count"),
            "items": ((snapshot.get("pods") or {}).get("items") or [])[:10],
        },
        "events": {
            "count": (snapshot.get("events") or {}).get("count"),
            "items": ((snapshot.get("events") or {}).get("items") or [])[:10],
        },
        "metrics": {
            "window": (snapshot.get("metrics") or {}).get("window"),
            "queries": [
                {"name": query.get("name"), "status": query.get("status"), "series": (query.get("series") or [])[:5]}
                for query in (snapshot.get("metrics") or {}).get("queries") or []
            ],
        },
        "missing": snapshot.get("missing") or [],
        "evidence": refs[:30],
    }


class RecordedDiagnosisModel:
    """Deterministic stand-in until a real model key is configured.

    It performs no inference: the result is labelled simulated and contains no
    command drafts, so it can only validate the graph/checkpoint pipeline.
    """

    name = "recorded-deterministic"
    prompt_version = PROMPT_VERSION
    simulated = True

    async def diagnose(self, snapshot: dict[str, Any]) -> DiagnosisOutput:
        target = snapshot.get("target") or {}
        pods = snapshot.get("pods") or {}
        events = snapshot.get("events") or {}
        evidence = snapshot.get("evidence") or []
        return DiagnosisOutput(
            summary=(
                f"记录式模型：{target.get('kind')}/{target.get('name')} 采集到 "
                f"{pods.get('count', 0)} 个 Pod、{events.get('count', 0)} 条事件、"
                f"{len(evidence)} 项证据。未调用真实模型。"
            ),
            hypotheses=[],
            missing_information=list(snapshot.get("missing") or []),
            observations={
                "pods": pods.get("count", 0),
                "events": events.get("count", 0),
                "target_uid": target.get("uid"),
            },
        )

    async def plan(self, snapshot: dict[str, Any], diagnosis: DiagnosisOutput) -> PlanOutput:
        return PlanOutput(drafts=[])


class OpenAIDiagnosisModel:
    """ChatOpenAI (OpenAI-compatible, e.g. DeepSeek) with strict structured output."""

    simulated = False
    prompt_version = PROMPT_VERSION

    def __init__(
        self,
        *,
        model_name: str,
        base_url: str,
        api_key: str,
        timeout_seconds: float = 60,
    ):
        from langchain_openai import ChatOpenAI

        self.name = f"openai:{model_name}"
        chat = ChatOpenAI(
            model=model_name,
            base_url=base_url,
            api_key=api_key,
            temperature=0,
            timeout=timeout_seconds,
            max_retries=1,
        )
        self._diagnose = chat.with_structured_output(DiagnosisOutput)
        self._plan = chat.with_structured_output(PlanOutput)

    @staticmethod
    def _messages(snapshot: dict[str, Any]) -> list[dict[str, str]]:
        return [
            {
                "role": "system",
                "content": (
                    "你是 Kubernetes 只读诊断助手。只依据给出的证据判断，证据不足时写入 "
                    "missing_information，不得编造；不要输出执行写入的命令。"
                ),
            },
            {
                "role": "user",
                "content": "故障证据快照：\n" + json.dumps(compact_snapshot(snapshot), ensure_ascii=False),
            },
        ]

    async def diagnose(self, snapshot: dict[str, Any]) -> DiagnosisOutput:
        return await invoke_with_repair(self._diagnose.ainvoke, self._messages(snapshot))

    async def plan(self, snapshot: dict[str, Any], diagnosis: DiagnosisOutput) -> PlanOutput:
        messages = self._messages(snapshot) + [
            {
                "role": "user",
                "content": "已得诊断：\n"
                + diagnosis.model_dump_json()
                + "\n请只给出只读 kubectl 草案（get/describe/logs/top/rollout），没有把握就返回空列表。",
            }
        ]
        return await invoke_with_repair(self._plan.ainvoke, messages)


def build_model(settings: AgentServiceSettings) -> DiagnosisModel:
    if settings.model == "recorded":
        return RecordedDiagnosisModel()
    if settings.model == "openai":
        if not settings.model_api_key:
            raise ValueError("AGENT_MODEL_API_KEY (or DEEPSEEK_API_KEY) is required for the openai model")
        if not settings.model_base_url:
            raise ValueError("AGENT_MODEL_BASE_URL (or DEEPSEEK_BASE_URL) is required for the openai model")
        return OpenAIDiagnosisModel(
            model_name=settings.model_name or "deepseek-chat",
            base_url=settings.model_base_url,
            api_key=settings.model_api_key,
            timeout_seconds=settings.model_timeout_seconds,
        )
    raise ValueError(f"Unknown agent model: {settings.model}")
