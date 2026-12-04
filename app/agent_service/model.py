from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Protocol

from app.agent_service.config import AgentServiceSettings
from app.agent_service.llm_http import build_http_clients
from app.agent_service.errors import DiagnosisModelError
from app.agent_service.schemas import DiagnosisOutput, PlanOutput
from app.context.redaction import redact_context_value, redact_text


PROMPT_VERSION = "pr6a-1"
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
    """Preserve diagnostic evidence, with per-section caps and a shared text budget."""
    evidence = snapshot.get("evidence") or []
    refs = [
        {"id": item.get("id"), "source": item.get("source"), "operation": item.get("operation"), "status": item.get("status")}
        for item in evidence
        if isinstance(item, dict)
    ]
    pods = (snapshot.get("pods") or {}).get("items") or []
    pods = sorted(pods, key=lambda item: not item.get("target_match", False))
    target = snapshot.get("target") or {}
    pod_names = {item.get("name") for item in pods if item.get("target_match")}

    def series_priority(item):
        labels = item.get("labels") or {}
        return not (
            labels.get("pod") in pod_names
            or (labels.get("deployment") is not None and labels.get("deployment") == target.get("name"))
        )

    trend = dict((snapshot.get("metrics") or {}).get("range") or {})
    points = trend.get("points") or []
    if len(points) > 32:
        trend["points"] = [points[round(index * (len(points) - 1) / 31)] for index in range(32)]

    selected = {
        "evidence": refs[:30],
        "scope": snapshot.get("scope"),
        "source_event": snapshot.get("source_event"),
        "supplementary_inputs": snapshot.get("supplementary_inputs") or [],
        "target": {key: value for key, value in target.items() if key != "raw_text"},
        "policy_facts": snapshot.get("policy_facts"),
        "logs": [
            {"pod": item.get("pod"), "text": redact_text(str(item.get("text") or "")[-4000:])}
            for item in (snapshot.get("logs") or [])[:2]
        ],
        "pods": {
            "count": (snapshot.get("pods") or {}).get("count"),
            "items": pods[:10],
        },
        "events": {
            "count": (snapshot.get("events") or {}).get("count"),
            "items": ((snapshot.get("events") or {}).get("items") or [])[:10],
        },
        "metrics": {
            "window": (snapshot.get("metrics") or {}).get("window"),
            "queries": [
                {"name": query.get("name"), "status": query.get("status"), "series": sorted(query.get("series") or [], key=series_priority)[:5]}
                for query in ((snapshot.get("metrics") or {}).get("queries") or [])[:10]
            ],
            "range": trend,
        },
        "missing": snapshot.get("missing") or [],
    }
    budget = [28_000]

    def bounded(value, depth=0):
        if budget[0] <= 0 or depth > 7:
            return "[truncated]"
        if isinstance(value, dict):
            result = {}
            for key, item in list(value.items())[:40]:
                if budget[0] <= 0:
                    break
                budget[0] -= len(str(key)) + 8
                result[str(key)[:128]] = bounded(item, depth + 1)
            return result
        if isinstance(value, list):
            result = []
            for item in value[:40]:
                if budget[0] <= 0:
                    break
                budget[0] -= 4
                result.append(bounded(item, depth + 1))
            return result
        if isinstance(value, str):
            value = redact_text(value, max_chars=max(0, min(4000, budget[0])))
        budget[0] -= len(json.dumps(value, ensure_ascii=False))
        return value

    result = bounded(redact_context_value(selected))
    result["prompt_truncated"] = budget[0] <= 0
    return result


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
        http_client, http_async_client = build_http_clients(base_url, timeout_seconds)
        chat = ChatOpenAI(
            model=model_name,
            base_url=base_url,
            api_key=api_key,
            temperature=0,
            timeout=timeout_seconds,
            max_retries=1,
            http_client=http_client,
            http_async_client=http_async_client,
        )
        # DeepSeek/OpenAI-compatible endpoints reject json_schema response_format;
        # json_mode plus an explicit schema keeps structured output portable.
        self._diagnose = chat.with_structured_output(DiagnosisOutput, method="json_mode")
        self._plan = chat.with_structured_output(PlanOutput, method="json_mode")

    @staticmethod
    def _messages(snapshot: dict[str, Any], schema: type) -> list[dict[str, str]]:
        instruction = (
            "你是 Kubernetes 只读诊断助手。只依据给出的证据判断，证据不足时写入 "
            "missing_information，不得编造。回复 supplementary_inputs 中最近的用户问题，参考其中标注的历史；历史观点不能替代证据。仅提出候选计划，不调用执行工具。"
            "只输出 JSON，不要 Markdown 代码块或解释。JSON 必须符合以下 schema：\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )
        return [
            {"role": "system", "content": instruction},
            {
                "role": "user",
                "content": "故障证据快照（JSON）：\n"
                + json.dumps(compact_snapshot(snapshot), ensure_ascii=False),
            },
        ]

    async def diagnose(self, snapshot: dict[str, Any]) -> DiagnosisOutput:
        messages = self._messages(snapshot, DiagnosisOutput)
        result = await invoke_with_repair(self._diagnose.ainvoke, messages)
        if isinstance(result, DiagnosisOutput):
            return result
        return DiagnosisOutput.model_validate(result)

    async def plan(self, snapshot: dict[str, Any], diagnosis: DiagnosisOutput) -> PlanOutput:
        messages = self._messages(snapshot, PlanOutput) + [
            {
                "role": "user",
                "content": "已得诊断（JSON）：\n"
                + diagnosis.model_dump_json()
                + "\n旧 drafts 返回空列表。请将建议放入 candidates，最多五项；每项是独立备选计划，不表示按顺序执行。"
                "候选可为只读查询，或 Deployment 扩容(scale)、滚动重启(restart)、受限容器资源调整(resources)、已验证 Revision 镜像回退(rollback)。禁止缩容和其他变更。"
                "scale 只允许增加 1 至 5 个副本，最终不超过 50；HPA 管理或事实未知时不建议扩容。"
                "变更目标必须是快照中的目标，preconditions 含 kind/name/uid/resource_version/replicas。"
                "expected_change 写清预期差异；evidence_refs 只能引用快照证据且不得为空。"
                "扩容 rollback.command_spec 必须恢复快照副本数，failure_action=restore_replicas；"
                "重启不可逆，rollback=null，failure_action=escalate_manual。"
                "verification 使用 deployment_available_replicas、pod_ready_ratio、error_rate 或 latency_p95_seconds，"
                "所有变更至少包含 deployment_available_replicas 达到目标副本数且 window_seconds>=300 的验证条件；其他条件也需有意义。查询无 preconditions/rollback/expected_change。"
                "若 policy_facts 缺失，仍可提出候选但不能编造缺失事实；控制面会独立拒绝不完整计划。"
                "每条 display_command 必须以 kubectl 子命令开头，并显式带 -n namespace；"
                "resource_kind/resource_name/namespace 必须与 command_spec 一致。"
                "arguments 仅包含固定选项，不得传任意 patch 或 API 路径；"
                "rollout 用 action=status/history；滚动重启的 command_spec.subcommand=restart，arguments={action:restart}，"
                "display_command 使用 kubectl rollout restart deployment/name -n namespace。"
                "resources 使用 kubectl set resources deployment/name -n namespace -c web --requests=cpu=50m,memory=64Mi --limits=cpu=250m,memory=128Mi；"
                "command_spec.subcommand=resources，arguments 为 container、requests_cpu、requests_memory、limits_cpu、limits_memory（均字符串）。"
                "request CPU10..250m、内存16..128Mi，limit不小于request且<=500m/256Mi。必须有完整快照，rollback恢复该容器原四字段，failure_action=restore_resources。"
                "rollback 使用 kubectl rollout undo deployment/name -n namespace --to-revision=N，command_spec.subcommand=rollback，arguments={revision:N}（整数）。"
                "N 只能来自 target.verified_revisions，同一UID、镜像固定digest、其余模板兼容；禁止自行推断历史健康；rollback=null，failure_action=escalate_manual。"
                "资源和镜像变更要求多副本、RollingUpdate、PDB允许；资源变更禁止HPA管理。新动作由部署策略独立启用，缺少证据则只建议查询。"
                "不要在 arguments 重复资源与 namespace。"
                "仅支持 Pod/Deployment/ReplicaSet/StatefulSet/DaemonSet/Job/CronJob/Service/Endpoints/Event，"
                "不得查询 Secret、跨 namespace 或使用 shell 语法，没有把握就返回空列表。只输出 JSON。",
            }
        ]
        result = await invoke_with_repair(self._plan.ainvoke, messages)
        if isinstance(result, PlanOutput):
            return result
        return PlanOutput.model_validate(result)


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
