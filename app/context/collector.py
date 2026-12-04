from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Protocol

import yaml

from app.context.admission import TargetScope, resolve_target
from app.context.config import ContextSettings
from app.context.errors import AdapterRejected, AdapterUnavailable, AdmissionError
from app.context.mcp import McpClient, McpResult, McpToolRejected
from app.context.prometheus import PrometheusClient
from app.context.redaction import redact_context_value, redact_text
from app.models.enums import ContextCompleteness
from app.work_orders.handlers import ContextClaim


SCHEMA_VERSION = "fault-context/1"
MAX_RETRYABLE_CODES = frozenset(
    {"mcp_timeout", "mcp_transport_error", "mcp_initialize_failed", "prometheus_timeout", "prometheus_transport_error", "collection_timeout"}
)


class ContextCollectionError(RuntimeError):
    """Terminal collection outcome; the handler turns it into a bounded task error."""

    def __init__(self, code: str, *, retryable: bool):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class McpLike(Protocol):
    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> McpResult: ...


class PrometheusLike(Protocol):
    async def server_time(self) -> datetime: ...

    async def instant(self, query: str) -> list[dict[str, Any]]: ...

    async def query_range(
        self, query: str, *, start: datetime, end: datetime, step_seconds: int
    ) -> list[dict[str, Any]]: ...


@dataclass(slots=True)
class Attempt:
    value: Any = None
    error_code: str | None = None
    duration_ms: float = 0
    size: int = 0


@dataclass(slots=True)
class EvidenceRecorder:
    items: list[dict[str, Any]] = field(default_factory=list)

    def add(
        self,
        *,
        source: str,
        operation: str,
        status: str,
        attempt: Attempt,
        note: str | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "id": f"ev-{len(self.items) + 1}",
            "source": source,
            "operation": operation,
            "status": status,
            "duration_ms": round(attempt.duration_ms),
            "bytes": attempt.size,
        }
        if attempt.error_code:
            item["error_code"] = attempt.error_code
        if note:
            item["note"] = note[:300]
        self.items.append(item)


@dataclass(slots=True)
class CollectionOutcome:
    scope: TargetScope
    completeness: ContextCompleteness
    payload: dict[str, Any]
    evidence: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    collected_at: datetime
    context_hash: str


def _serialized_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _canonical_hash(value: Any) -> str:
    serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


POD_ROW = re.compile(r"^\S+\s+\S+\s+\S+\s+(\S+)\s+(\d+/\d+)\s+(\S+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)")


class ContextCollector:
    """Bounded, read-only evidence collection for exactly one work order."""

    def __init__(
        self,
        settings: ContextSettings,
        *,
        mcp_factory: Callable[[], McpLike] | None = None,
        prometheus_factory: Callable[[], PrometheusLike] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.settings = settings
        self._mcp_factory = mcp_factory
        self._prometheus_factory = prometheus_factory
        self._now = now

    def _mcp(self) -> McpLike:
        if self._mcp_factory is not None:
            return self._mcp_factory()
        if not self.settings.mcp_url:
            raise ContextCollectionError("mcp_not_configured", retryable=False)
        return McpClient(self.settings.mcp_url, timeout=self.settings.mcp_timeout_seconds)

    def _prometheus(self) -> PrometheusLike | None:
        if self._prometheus_factory is not None:
            return self._prometheus_factory()
        if not self.settings.prometheus_url:
            return None
        return PrometheusClient(self.settings.prometheus_url, timeout=self.settings.prometheus_timeout_seconds)

    async def _attempt(
        self, source: str, operation: str, factory: Callable[[], Any], *, deadline: datetime
    ) -> Attempt:
        started = time.monotonic()
        remaining = (deadline - self._now()).total_seconds()
        if remaining <= 0:
            return Attempt(error_code="collection_timeout", duration_ms=(time.monotonic() - started) * 1000)
        try:
            value = await factory()
            if isinstance(value, McpResult):
                size = len(value.text)
            else:
                size = _serialized_size(value)
            return Attempt(value=value, duration_ms=(time.monotonic() - started) * 1000, size=size)
        except McpToolRejected as error:
            return Attempt(
                error_code="target_not_found" if error.not_found else "mcp_tool_rejected",
                duration_ms=(time.monotonic() - started) * 1000,
            )
        except AdapterUnavailable as error:
            return Attempt(error_code=str(error), duration_ms=(time.monotonic() - started) * 1000)
        except AdapterRejected as error:
            return Attempt(error_code=str(error), duration_ms=(time.monotonic() - started) * 1000)
        except TimeoutError:
            return Attempt(error_code="collection_timeout", duration_ms=(time.monotonic() - started) * 1000)

    @staticmethod
    def _is_empty(text: str) -> bool:
        stripped = text.strip()
        return not stripped or "No events found" in stripped or "No resources found" in stripped

    def _status_for(self, attempt: Attempt, *, empty: bool) -> str:
        if attempt.error_code:
            return "error"
        if attempt.value is not None and empty:
            return "empty"
        return "ok"

    async def collect(self, claim: ContextClaim) -> CollectionOutcome:
        try:
            scope = resolve_target(claim.event_payloads, self.settings)
        except AdmissionError as error:
            raise ContextCollectionError(error.code, retryable=False) from error

        deadline = min(
            self._now() + timedelta(seconds=self.settings.collect_timeout_seconds),
            claim.deadline,
        )
        recorder = EvidenceRecorder()
        errors: list[dict[str, Any]] = []
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "collector_version": self.settings.collector_version,
            "source_event": self._source_event(claim),
            "scope": {
                "cluster": scope.cluster,
                "namespace": scope.namespace,
                "workload": {"kind": scope.kind, "name": scope.name},
            },
            "target": {},
            "pods": {"count": 0, "items": []},
            "events": {"count": 0, "items": []},
            "logs": [],
            "metrics": {"source": "prometheus" if self.settings.has_prometheus else None, "queries": []},
            "missing": [] if self.settings.has_prometheus else ["prometheus"],
        }
        payload["missing"].extend(["trace", "central_logs"])

        mcp = self._mcp()
        try:
            connect = await self._attempt("k8s_mcp", "initialize", mcp.connect, deadline=deadline)
            if connect.error_code:
                raise ContextCollectionError(connect.error_code, retryable=connect.error_code in MAX_RETRYABLE_CODES)
            await self._collect_target(mcp, scope, recorder, errors, payload, deadline)
            await self._collect_pods(mcp, scope, recorder, errors, payload, deadline)
            await self._collect_events(mcp, scope, recorder, errors, payload, deadline)
            await self._collect_top(mcp, scope, recorder, errors, payload, deadline)
            await self._collect_logs(mcp, scope, recorder, errors, payload, deadline)
            if scope.kind == "Deployment":
                await self._collect_policy_facts(mcp, scope, recorder, errors, payload, deadline)
        finally:
            await mcp.close()

        await self._collect_metrics(scope, recorder, errors, payload, deadline)

        payload, truncated = self._fit_payload(payload)
        if truncated:
            payload["missing"].append("payload_truncated")
        completeness = (
            ContextCompleteness.PARTIAL
            if errors or truncated or any(key in payload["missing"] for key in ("pod_membership_unverified", "policy_safety_unknown"))
            else ContextCompleteness.COMPLETE
        )
        collected_at = self._now()
        # The Agent-service contract binds analyses to a canonical hash of the exact
        # evidence snapshot it receives, so hash the redacted snapshot (payload + evidence).
        redacted_payload = redact_context_value(payload)
        redacted_evidence = redact_context_value(recorder.items)
        snapshot = {**redacted_payload, "evidence": redacted_evidence}
        context_hash = _canonical_hash(snapshot)
        return CollectionOutcome(
            scope=scope,
            completeness=completeness,
            payload=redacted_payload,
            evidence=redacted_evidence,
            errors=errors,
            collected_at=collected_at,
            context_hash=context_hash,
        )

    @staticmethod
    def _source_event(claim: ContextClaim) -> dict[str, Any]:
        if not claim.event_payloads:
            return {}
        payload = claim.event_payloads[0]
        return {
            "source": payload.get("source"),
            "external_event_id": payload.get("external_event_id"),
            "occurred_at": payload.get("occurred_at"),
            "root_cause": payload.get("root_cause"),
            "automation_mode": payload.get("automation_mode"),
        }

    def _record_error(
        self,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        *,
        source: str,
        operation: str,
        attempt: Attempt,
        status: str,
        note: str | None = None,
    ) -> None:
        recorder.add(source=source, operation=operation, status=status, attempt=attempt, note=note)
        if attempt.error_code:
            errors.append(
                {
                    "code": attempt.error_code,
                    "source": source,
                    "operation": operation,
                    "retryable": attempt.error_code in MAX_RETRYABLE_CODES,
                }
            )

    async def _collect_target(
        self,
        mcp: McpLike,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        attempt = await self._attempt(
            "k8s_mcp",
            "resources_get",
            lambda: mcp.call_tool(
                "resources_get",
                {"apiVersion": scope.api_version, "kind": scope.kind, "namespace": scope.namespace, "name": scope.name},
            ),
            deadline=deadline,
        )
        if attempt.error_code:
            self._record_error(
                recorder, errors, source="k8s_mcp", operation="resources_get", attempt=attempt, status="error"
            )
            raise ContextCollectionError(
                attempt.error_code if attempt.error_code != "target_not_found" else "target_not_found",
                retryable=attempt.error_code in MAX_RETRYABLE_CODES,
            )
        text: str = attempt.value.text  # type: ignore[union-attr]
        document = self._parse_yaml(text)
        payload["target"] = self._summarize_target(scope, document, text)
        recorder.add(source="k8s_mcp", operation="resources_get", status="ok", attempt=attempt)

    async def _collect_policy_facts(self, mcp, scope, recorder, errors, payload, deadline):
        """Bounded read-only safety inputs. Unparsed/truncated lists stay unknown."""
        facts: dict[str, Any] = {"collected_at": self._now().isoformat(), "enrolled": None,
                                 "hpa_enabled": None, "pdb_disruptions_allowed": None}
        payload["policy_facts"] = facts
        requests = [
            ("namespace", "resources_get", {"apiVersion": "v1", "kind": "Namespace", "name": scope.namespace}),
            ("hpa", "resources_list", {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler", "namespace": scope.namespace}),
            ("pdb", "resources_list", {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "namespace": scope.namespace}),
        ]
        documents = {}
        for key, tool, arguments in requests:
            attempt = await self._attempt("k8s_mcp", "policy_" + key,
                                          lambda t=tool, a=arguments: mcp.call_tool(t, a), deadline=deadline)
            document = self._parse_yaml(attempt.value.text) if attempt.value else None
            if attempt.value and attempt.value.truncated:
                attempt.error_code = "policy_facts_truncated"
            if key != "namespace" and attempt.value and not attempt.error_code:
                if attempt.value.truncated:
                    attempt.error_code = "policy_list_truncated"
                elif not isinstance(document, dict):
                    document = await self._policy_list_document(mcp, scope, arguments, attempt.value.text,
                                                                recorder, errors, deadline)
            valid = isinstance(document, dict)
            if key == "namespace":
                valid = valid and document.get("kind") == "Namespace" and (document.get("metadata") or {}).get("name") == scope.namespace
            else:
                valid = valid and isinstance(document.get("items"), list) and len(document["items"]) <= self.settings.max_workloads and not (document.get("metadata") or {}).get("continue")
            if not attempt.error_code and not valid:
                attempt.error_code = "policy_facts_unparsed"
            self._record_error(recorder, errors, source="k8s_mcp", operation="policy_" + key,
                               attempt=attempt, status="error" if attempt.error_code else "ok")
            if not attempt.error_code:
                documents[key] = document
        namespace = documents.get("namespace")
        if namespace:
            facts["enrolled"] = (namespace.get("metadata", {}).get("labels") or {}).get("ops-agent.io/enrolled") == "true"
        hpa = documents.get("hpa")
        if hpa is not None:
            items = hpa["items"]
            if all(isinstance(i, dict) and (i.get("metadata") or {}).get("namespace") == scope.namespace
                   and isinstance((i.get("spec") or {}).get("scaleTargetRef"), dict)
                   and all(isinstance(i["spec"]["scaleTargetRef"].get(k), str) and i["spec"]["scaleTargetRef"][k] for k in ("kind", "name")) for i in items):
                facts["hpa_enabled"] = any((i["spec"]["scaleTargetRef"].get("kind"), i["spec"]["scaleTargetRef"].get("name")) == (scope.kind, scope.name) for i in items)
        pdb = documents.get("pdb")
        labels = (payload["target"].get("spec") or {}).get("template_labels")
        if pdb is not None and labels:
            allowances = []
            for item in pdb["items"]:
                if not isinstance(item, dict) or (item.get("metadata") or {}).get("namespace") != scope.namespace:
                    break
                selector = (item.get("spec") or {}).get("selector")
                # Null selector selects nothing; empty policy/v1 selector selects all.
                if selector is None:
                    continue
                if not self._valid_selector(selector):
                    break
                empty_selector = not selector.get("matchLabels") and not selector.get("matchExpressions")
                if empty_selector or self._pod_matches(scope, {"target": {"spec": {"selector": selector}}}, {"labels": labels}):
                    value = (item.get("status") or {}).get("disruptionsAllowed")
                    metadata, status = item.get("metadata") or {}, item.get("status") or {}
                    if (type(value) is not int or value < 0 or not metadata.get("generation")
                            or status.get("observedGeneration") != metadata.get("generation")):
                        break
                    allowances.append(value)
            else:
                facts["pdb_disruptions_allowed"] = min(allowances) if allowances else 1
        facts["evidence_refs"] = [i["id"] for i in recorder.items if i["operation"].startswith("policy_") and i["status"] == "ok"]
        if any(facts[key] is None for key in ("enrolled", "hpa_enabled", "pdb_disruptions_allowed")):
            payload["missing"].append("policy_safety_unknown")

    @staticmethod
    def _valid_selector(selector):
        if not isinstance(selector, dict) or set(selector) - {"matchLabels", "matchExpressions"}:
            return False
        labels = selector.get("matchLabels", {})
        expressions = selector.get("matchExpressions", [])
        if not isinstance(labels, dict) or not isinstance(expressions, list):
            return False
        for item in expressions:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                return False
            op, values = item.get("operator"), item.get("values", [])
            if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                return False
            if op in {"In", "NotIn"} and not values:
                return False
            if op in {"Exists", "DoesNotExist"} and values:
                return False
            if op not in {"In", "NotIn", "Exists", "DoesNotExist"}:
                return False
        return all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items())

    async def _policy_list_document(self, mcp, scope, arguments, text, recorder, errors, deadline):
        # This MCP returns an empty text block for a successful empty list and
        # a table otherwise. Never infer absence after errors or truncation.
        lines = text.strip().splitlines()
        if not lines or text.strip() in {"No resources found", "# No resources found"}:
            return {"items": []}
        if lines[0].split()[:4] != ["NAMESPACE", "APIVERSION", "KIND", "NAME"]:
            return None
        if len(lines) - 1 > self.settings.max_workloads:
            return None
        items = []
        for line in lines[1:]:
            columns = line.split()
            if len(columns) < 4 or columns[:3] != [scope.namespace, arguments["apiVersion"], arguments["kind"]]:
                return None
            name = columns[3]
            if len(name) > 253 or not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", name):
                return None
            attempt = await self._attempt("k8s_mcp", "policy_object", lambda: mcp.call_tool(
                "resources_get", {**arguments, "name": name}), deadline=deadline)
            obj = self._parse_yaml(attempt.value.text) if attempt.value and not attempt.value.truncated else None
            metadata = (obj.get("metadata") or {}) if isinstance(obj, dict) else {}
            if not attempt.error_code and (not obj or obj.get("kind") != arguments["kind"] or metadata.get("name") != name or metadata.get("namespace") != scope.namespace):
                attempt.error_code = "policy_object_unparsed"
            self._record_error(recorder, errors, source="k8s_mcp", operation="policy_object:" + name,
                               attempt=attempt, status="error" if attempt.error_code else "ok")
            if attempt.error_code:
                return None
            items.append(obj)
        return {"items": items}

    async def _collect_pods(
        self,
        mcp: McpLike,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        attempt = await self._attempt(
            "k8s_mcp",
            "pods_list_in_namespace",
            lambda: mcp.call_tool("pods_list_in_namespace", {"namespace": scope.namespace}),
            deadline=deadline,
        )
        empty = attempt.error_code is None and self._is_empty(attempt.value.text if attempt.value else "")
        self._record_error(
            recorder, errors, source="k8s_mcp", operation="pods_list_in_namespace", attempt=attempt,
            status=self._status_for(attempt, empty=empty),
        )
        if attempt.error_code or attempt.value is None:
            return
        text = attempt.value.text
        items = self._parse_pods(text)
        selector = ((payload["target"].get("spec") or {}).get("selector") or {})
        if scope.kind != "Pod" and (not selector or any(item.get("labels") is None for item in items)):
            payload["missing"].append("pod_membership_unverified")
        for item in items:
            item["target_match"] = self._pod_matches(scope, payload, item)
        # Preserve the target's pods before applying namespace-wide output caps.
        items.sort(key=lambda item: not item["target_match"])
        payload["pods"] = {
            "count": len(items),
            "items": items[: self.settings.max_pods],
            "raw_text": redact_text(text, max_chars=self.settings.max_evidence_text),
        }
        if len(items) > self.settings.max_pods:
            payload["missing"].append("pods_truncated")

    async def _collect_events(
        self,
        mcp: McpLike,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        attempt = await self._attempt(
            "k8s_mcp",
            "events_list",
            lambda: mcp.call_tool("events_list", {"namespace": scope.namespace}),
            deadline=deadline,
        )
        empty = attempt.error_code is None and self._is_empty(attempt.value.text if attempt.value else "")
        self._record_error(
            recorder, errors, source="k8s_mcp", operation="events_list", attempt=attempt,
            status=self._status_for(attempt, empty=empty),
        )
        if attempt.error_code or attempt.value is None:
            return
        text = attempt.value.text
        rows = [line for line in text.splitlines()[1:] if line.strip()]
        payload["events"] = {
            "count": len(rows),
            "items": rows[: self.settings.max_events],
            "raw_text": redact_text(text, max_chars=self.settings.max_evidence_text),
        }

    async def _collect_top(
        self,
        mcp: McpLike,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        attempt = await self._attempt(
            "k8s_mcp",
            "pods_top",
            lambda: mcp.call_tool("pods_top", {"namespace": scope.namespace}),
            deadline=deadline,
        )
        empty = attempt.error_code is None and self._is_empty(attempt.value.text if attempt.value else "")
        self._record_error(
            recorder, errors, source="k8s_mcp", operation="pods_top", attempt=attempt,
            status=self._status_for(attempt, empty=empty),
        )
        if attempt.error_code or attempt.value is None:
            return
        payload["top"] = {"raw_text": redact_text(attempt.value.text, max_chars=self.settings.max_evidence_text)}

    async def _collect_logs(
        self,
        mcp: McpLike,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        pods = self._matching_pod_names(scope, payload)
        if not pods:
            recorder.add(
                source="k8s_mcp",
                operation="pods_log",
                status="empty",
                attempt=Attempt(),
                note="no_matching_pods",
            )
            return
        remaining_lines = self.settings.max_log_lines
        for pod in pods[:2]:
            tail = max(10, min(remaining_lines, self.settings.max_log_lines))
            attempt = await self._attempt(
                "k8s_mcp",
                "pods_log",
                lambda pod=pod, tail=tail: mcp.call_tool(
                    "pods_log", {"namespace": scope.namespace, "name": pod, "tail": tail}
                ),
                deadline=deadline,
            )
            self._record_error(
                recorder, errors, source="k8s_mcp", operation=f"pods_log:{pod}", attempt=attempt,
                status=self._status_for(attempt, empty=self._is_empty(attempt.value.text if attempt.value else "")),
            )
            if attempt.error_code or attempt.value is None:
                continue
            text = redact_text(attempt.value.text, max_chars=self.settings.max_evidence_text)
            lines = text.splitlines()
            if len(lines) > remaining_lines:
                lines = lines[-remaining_lines:]
            remaining_lines -= len(lines)
            payload["logs"].append(
                {"pod": pod, "tail_lines": tail, "returned_lines": len(lines), "text": "\n".join(lines)}
            )
            if remaining_lines <= 0:
                break

    def _matching_pod_names(self, scope: TargetScope, payload: dict[str, Any]) -> list[str]:
        if scope.kind == "Pod":
            return [scope.name]
        names = [
            item["name"]
            for item in payload["pods"].get("items", [])
            if isinstance(item, dict) and self._pod_matches(scope, payload, item)
        ]
        return names

    @staticmethod
    def _pod_matches(scope: TargetScope, payload: dict[str, Any], pod: dict[str, Any]) -> bool:
        if scope.kind == "Pod":
            return pod.get("name") == scope.name
        selector = ((payload.get("target") or {}).get("spec") or {}).get("selector") or {}
        labels = pod.get("labels")
        if not selector or not isinstance(labels, dict):
            return False
        match_labels = selector.get("matchLabels") or {}
        expressions = selector.get("matchExpressions") or []
        if not match_labels and not expressions:
            return False
        if any(labels.get(key) != value for key, value in match_labels.items()):
            return False
        for expression in expressions:
            key, operator = expression.get("key"), expression.get("operator")
            values = expression.get("values") or []
            if operator == "In":
                matches = key in labels and labels[key] in values
            elif operator == "NotIn":
                matches = key not in labels or labels[key] not in values
            elif operator == "Exists":
                matches = key in labels
            elif operator == "DoesNotExist":
                matches = key not in labels
            else:
                return False
            if not matches:
                return False
        return True

    async def _collect_metrics(
        self,
        scope: TargetScope,
        recorder: EvidenceRecorder,
        errors: list[dict[str, Any]],
        payload: dict[str, Any],
        deadline: datetime,
    ) -> None:
        client = self._prometheus()
        if client is None:
            recorder.add(
                source="prometheus",
                operation="configure",
                status="empty",
                attempt=Attempt(),
                note="prometheus_not_configured",
            )
            return
        namespace = scope.namespace
        queries: list[tuple[str, str, bool]] = [
            ("pod_ready", f'sum by (pod) (kube_pod_status_ready{{namespace="{namespace}",condition="true"}})', False),
            ("pod_restarts", f'sum by (pod, container) (kube_pod_container_status_restarts_total{{namespace="{namespace}"}})', False),
            ("pod_memory_working_set", f'sum by (pod, container) (container_memory_working_set_bytes{{namespace="{namespace}",container!="",container!="POD"}})', False),
            ("pod_cpu_rate", f'sum by (pod) (rate(container_cpu_usage_seconds_total{{namespace="{namespace}",container!="",container!="POD"}}[5m]))', False),
            ("deployment_replicas", f'max by (deployment) (kube_deployment_status_replicas{{namespace="{namespace}"}})', False),
            ("deployment_available", f'max by (deployment) (kube_deployment_status_replicas_available{{namespace="{namespace}"}})', False),
        ]
        window_end = self._now()
        try:
            server_time = await client.server_time()
            window_end = server_time
        except (AdapterUnavailable, AdapterRejected):
            pass
        window_start = window_end - timedelta(seconds=self.settings.metric_window_seconds)
        payload["metrics"].update(
            {
                "window": {
                    "start": window_start.isoformat(),
                    "end": window_end.isoformat(),
                    "step_seconds": self.settings.metric_step_seconds,
                },
                "queries": [],
            }
        )
        prometheus_down = False
        for name, query, ranged in queries:
            if prometheus_down:
                payload["metrics"]["queries"].append({"name": name, "query": query, "status": "skipped"})
                continue
            attempt = await self._attempt(
                "prometheus", name, lambda query=query: client.instant(query), deadline=deadline
            )
            series = attempt.value or []
            empty = not attempt.error_code and not series
            self._record_error(
                recorder, errors, source="prometheus", operation=name, attempt=attempt,
                status=self._status_for(attempt, empty=empty),
            )
            payload["metrics"]["queries"].append(
                {
                    "name": name,
                    "query": query,
                    "status": "error" if attempt.error_code else ("empty" if empty else "ok"),
                    "series": self._compact_series(series) if not attempt.error_code else [],
                }
            )
            if attempt.error_code in {"prometheus_timeout", "prometheus_transport_error"}:
                prometheus_down = True

        if prometheus_down:
            return
        range_query = (
            f'sum(container_memory_working_set_bytes{{namespace="{namespace}",container!="",container!="POD"}})'
        )
        attempt = await self._attempt(
            "prometheus",
            "memory_window",
            lambda: client.query_range(
                range_query,
                start=window_start,
                end=window_end,
                step_seconds=self.settings.metric_step_seconds,
            ),
            deadline=deadline,
        )
        points = self._compact_range(attempt.value or [])
        self._record_error(
            recorder, errors, source="prometheus", operation="memory_window", attempt=attempt,
            status=self._status_for(attempt, empty=not points),
        )
        payload["metrics"]["range"] = {
            "name": "memory_window",
            "query": range_query,
            "points": points,
            "status": "error" if attempt.error_code else ("empty" if not points else "ok"),
        }
        await self._collect_resource_history(client, scope, recorder, errors, payload, deadline, window_end)

    async def _collect_resource_history(self, client, scope, recorder, errors, payload, deadline, end):
        pods = [p["name"] for p in payload["pods"]["items"] if p.get("target_match") is True]
        if not pods or len(pods) > 20 or any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", p) for p in pods):
            return
        # Bounded per-container history for identified target Pods, never namespace aggregates.
        start = end - timedelta(seconds=min(3600, self.settings.metric_window_seconds))
        step = max(60, self.settings.metric_step_seconds)
        selector = f'namespace="{scope.namespace}",pod=~{json.dumps("|".join(re.escape(p) for p in pods))},container!="",container!="POD"'
        history = {"start": start.isoformat(), "end": end.isoformat(), "step_seconds": step}
        for name, expression in (
            ("cpu", f"rate(container_cpu_usage_seconds_total{{{selector}}}[5m])"),
            ("memory", f"container_memory_working_set_bytes{{{selector}}}"),
        ):
            query = f"sum by (pod, container) ({expression})"
            attempt = await self._attempt("prometheus", "resource_history_" + name,
                lambda query=query: client.query_range(query, start=start, end=end, step_seconds=step), deadline=deadline)
            series = attempt.value or []
            self._record_error(recorder, errors, source="prometheus", operation="resource_history_" + name,
                attempt=attempt, status=self._status_for(attempt, empty=not series))
            history[name] = {"query": query, "status": "error" if attempt.error_code else ("ok" if series else "empty"),
                "series": [{"metric": {k: v for k, v in s.get("metric", {}).items() if k in {"pod", "container"}},
                    "values": s.get("values", [])[-121:]} for s in series[:100]] if not attempt.error_code else []}
        payload["metrics"]["resource_history"] = history

    @staticmethod
    def _compact_series(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
        compact = []
        for item in series:
            metric = item.get("metric") or {}
            value = item.get("value") or [0, "NaN"]
            compact.append(
                {
                    "labels": {key: metric[key] for key in ("pod", "container", "node", "deployment") if key in metric},
                    "value": value[1],
                }
            )
        return compact

    @staticmethod
    def _compact_range(series: list[dict[str, Any]]) -> list[list[float]]:
        if not series:
            return []
        values = series[0].get("values") or []
        return [[float(ts), float(value)] for ts, value in values if value not in ("NaN", "+Inf", "-Inf")]

    @staticmethod
    def _parse_yaml(text: str) -> dict[str, Any] | None:
        try:
            document = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        return document if isinstance(document, dict) else None

    def _summarize_target(
        self, scope: TargetScope, document: dict[str, Any] | None, raw_text: str
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "api_version": scope.api_version,
            "kind": scope.kind,
            "name": scope.name,
            "namespace": scope.namespace,
            "raw_text": redact_text(raw_text, max_chars=self.settings.max_evidence_text),
        }
        if document is None:
            summary["parse_status"] = "unparsed"
            return summary
        metadata = document.get("metadata") or {}
        summary.update(
            {
                "parse_status": "parsed",
                "uid": metadata.get("uid"),
                "resource_version": metadata.get("resourceVersion"),
                "created_at": metadata.get("creationTimestamp"),
                "labels": metadata.get("labels") or {},
            }
        )
        spec = document.get("spec") or {}
        status = document.get("status") or {}
        if scope.kind == "Pod":
            summary["spec"] = {
                "node_name": spec.get("nodeName"),
                "service_account": spec.get("serviceAccountName"),
                "containers": [
                    {"name": item.get("name"), "image": item.get("image"),
                     "resources": self._resource_configuration(item)}
                    for item in spec.get("containers") or []
                    if isinstance(item, dict)
                ],
            }
            summary["status"] = {
                "phase": status.get("phase"),
                "qos_class": status.get("qosClass"),
                "container_statuses": [
                    {
                        "name": item.get("name"),
                        "ready": item.get("ready"),
                        "restart_count": item.get("restartCount"),
                        "state": item.get("state"),
                    }
                    for item in status.get("containerStatuses") or []
                    if isinstance(item, dict)
                ],
            }
        else:
            summary["spec"] = {
                "replicas": spec.get("replicas"),
                "selector": spec.get("selector"),
                "template_labels": ((spec.get("template") or {}).get("metadata") or {}).get("labels"),
                "strategy": spec.get("strategy"),
                "paused": spec.get("paused", False),
                "containers": [
                    {"name": item.get("name"), "image": item.get("image"),
                     "resources": self._resource_configuration(item)}
                    for item in ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
                    if isinstance(item, dict)
                ],
            }
            from app.operations.templates import image_independent_hash
            summary["image_independent_hash"] = image_independent_hash(spec.get("template") or {})
            summary["status"] = {
                key: status.get(key)
                for key in (
                    "replicas", "ready_replicas", "available_replicas", "unavailable_replicas",
                    "updated_replicas", "conditions",
                )
                if key in status
            }
            # Kubernetes uses camelCase; keep both spellings stable for the UI/diagnosis prompt.
            for source_key, target_key in (
                ("readyReplicas", "ready_replicas"),
                ("availableReplicas", "available_replicas"),
                ("unavailableReplicas", "unavailable_replicas"),
                ("updatedReplicas", "updated_replicas"),
            ):
                if source_key in status:
                    summary["status"][target_key] = status[source_key]
        return summary

    @staticmethod
    def _parse_pods(text: str) -> list[dict[str, Any]]:
        items = []
        has_labels = bool(text.splitlines()) and text.splitlines()[0].rstrip().endswith("LABELS")
        for line in text.splitlines():
            match = POD_ROW.match(line)
            if not match:
                continue
            items.append(
                {
                    "name": match.group(1),
                    "ready": match.group(2),
                    "status": match.group(3),
                    "restarts": int(match.group(4)),
                    "age": match.group(5),
                    "ip": match.group(6),
                    "node": match.group(7),
                    "labels": (
                        dict(part.split("=", 1) for part in line.split()[-1].split(",") if "=" in part)
                        if has_labels else None
                    ),
                }
            )
        return items

    @staticmethod
    def _resource_configuration(container):
        resources = container.get("resources", {})
        if not isinstance(resources, dict):
            return None
        result = {}
        for group in ("requests", "limits"):
            values = resources.get(group, {})
            if not isinstance(values, dict):
                return None
            result[group] = {key: str(value)[:64] for key, value in values.items() if key in {"cpu", "memory"}}
        return result

    def _fit_payload(self, payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        limit = self.settings.max_payload_bytes
        if _serialized_size(payload) <= limit:
            return payload, False
        truncated = False
        # Cheapest loss first: keep summaries, shed long raw text and log bodies.
        for item in payload.get("logs", []):
            item["text"] = redact_text(item.get("text", ""), max_chars=2000)
        truncated = True
        if _serialized_size(payload) <= limit:
            return payload, truncated
        payload["logs"] = []
        payload["missing"].append("logs_omitted")
        if _serialized_size(payload) <= limit:
            return payload, truncated
        for key in ("events", "pods", "top", "target"):
            section = payload.get(key)
            if isinstance(section, dict) and "raw_text" in section:
                section["raw_text"] = redact_text(section["raw_text"], max_chars=1000)
        if _serialized_size(payload) <= limit:
            return payload, truncated
        for query in payload.get("metrics", {}).get("queries", []):
            query["series"] = (query.get("series") or [])[:20]
        payload.get("metrics", {}).pop("range", None)
        if _serialized_size(payload) > limit:
            payload.get("metrics", {}).pop("resource_history", None)
            payload["missing"].append("resource_history_omitted")
        return payload, truncated
