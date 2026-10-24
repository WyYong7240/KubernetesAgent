from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.agent_service.config import AgentServiceSettings
from app.context.admission import ALLOWED_RESOURCE_KINDS, API_VERSIONS
from app.context.errors import AdapterRejected, AdapterUnavailable
from app.context.mcp import McpClient, McpToolRejected
from app.context.prometheus import PrometheusClient
from app.context.redaction import redact_text


MAX_TOOL_OUTPUT = 8000
NAMESPACE_PATTERN = __import__("re").compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")

PROMETHEUS_QUERIES = {
    "pod_ready": 'sum by (pod) (kube_pod_status_ready{namespace="{ns}",condition="true"})',
    "pod_restarts": 'sum by (pod, container) (kube_pod_container_status_restarts_total{namespace="{ns}"})',
    "pod_memory": 'sum by (pod, container) (container_memory_working_set_bytes{namespace="{ns}",container!="",container!="POD"})',
    "pod_cpu": 'sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="{ns}",container!="",container!="POD"}[5m]))',
    "deployment_replicas": 'max by (deployment) (kube_deployment_status_replicas{namespace="{ns}"})',
    "deployment_available": 'max by (deployment) (kube_deployment_status_replicas_available{namespace="{ns}"})',
}


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


class ToolDenied(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _clip(text: str) -> str:
    text = redact_text(text, max_chars=MAX_TOOL_OUTPUT)
    return text


class ReadOnlyTools:
    """Read-only Kubernetes MCP and Prometheus tools admitted by the same scope rules as PR4."""

    def __init__(self, settings: AgentServiceSettings):
        self.settings = settings

    def _namespace(self, arguments: dict[str, Any]) -> str:
        namespace = str(arguments.get("namespace") or "").strip()
        if not namespace or not NAMESPACE_PATTERN.match(namespace):
            raise ToolDenied("namespace_invalid")
        if namespace not in self.settings.allowed_namespaces:
            raise ToolDenied("namespace_not_allowed")
        from app.security.identity import current_principal
        identity = current_principal.get()
        if identity and not identity.development and namespace not in identity.namespaces:
            raise ToolDenied("namespace_not_authorized")
        return namespace

    def _kind(self, arguments: dict[str, Any]) -> str:
        raw = str(arguments.get("kind") or "").strip()
        kind = {item.lower(): item for item in ALLOWED_RESOURCE_KINDS}.get(raw.lower())
        if kind is None:
            raise ToolDenied("resource_kind_not_allowed")
        return kind

    async def _mcp(self, tool: str, arguments: dict[str, Any]) -> str:
        if not self.settings.mcp_url:
            raise ToolDenied("mcp_not_configured")
        async with McpClient(self.settings.mcp_url, timeout=self.settings.mcp_timeout_seconds) as client:
            result = await client.call_tool(tool, arguments)
        return _clip(result.text)

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            if name == "list_pods":
                namespace = self._namespace(arguments)
                return await self._mcp("pods_list_in_namespace", {"namespace": namespace})
            if name == "get_resource":
                namespace = self._namespace(arguments)
                kind = self._kind(arguments)
                resource_name = str(arguments.get("name") or "").strip()
                if not resource_name:
                    raise ToolDenied("resource_name_required")
                return await self._mcp(
                    "resources_get",
                    {
                        "apiVersion": API_VERSIONS[kind],
                        "kind": kind,
                        "namespace": namespace,
                        "name": resource_name,
                    },
                )
            if name == "list_resources":
                namespace = self._namespace(arguments)
                kind = self._kind(arguments)
                return await self._mcp(
                    "resources_list",
                    {"apiVersion": API_VERSIONS[kind], "kind": kind, "namespace": namespace},
                )
            if name == "pod_logs":
                namespace = self._namespace(arguments)
                pod = str(arguments.get("pod") or "").strip()
                if not pod:
                    raise ToolDenied("pod_name_required")
                try:
                    tail = int(arguments.get("tail", 100))
                except (TypeError, ValueError):
                    raise ToolDenied("invalid_tail") from None
                tail = max(1, min(tail, 500))
                return await self._mcp("pods_log", {"namespace": namespace, "name": pod, "tail": tail})
            if name == "list_events":
                namespace = self._namespace(arguments)
                return await self._mcp("events_list", {"namespace": namespace})
            if name == "top_pods":
                namespace = self._namespace(arguments)
                return await self._mcp("pods_top", {"namespace": namespace})
            if name == "namespace_metrics":
                return await self._metrics(arguments)
        except ToolDenied as error:
            return f"error: {error.code}"
        except AdapterUnavailable as error:
            return f"error: {error}"
        except AdapterRejected as error:
            return f"error: {error}"
        except McpToolRejected as error:
            return _clip(f"error: tool_error: {error.message}")
        except Exception as error:  # noqa: BLE001 - never leak driver details to the model
            return f"error: tool_failed_{type(error).__name__.lower()[:40]}"
        return "error: unknown_tool"

    async def _metrics(self, arguments: dict[str, Any]) -> str:
        namespace = self._namespace(arguments)
        if not self.settings.prometheus_url:
            raise ToolDenied("prometheus_not_configured")
        async with PrometheusClient(
            self.settings.prometheus_url, timeout=self.settings.prometheus_timeout_seconds
        ) as client:
            payload: dict[str, list[dict[str, Any]]] = {}
            for name, template in PROMETHEUS_QUERIES.items():
                series = await client.instant(template.replace("{ns}", namespace))
                payload[name] = [
                    {"labels": item.get("metric", {}), "value": (item.get("value") or [None, None])[1]}
                    for item in series[:20]
                ]
        return _clip(json.dumps(payload, ensure_ascii=False))

    @staticmethod
    def specs() -> list[dict[str, Any]]:
        namespace = {
            "type": "string",
            "description": "Kubernetes namespace; must be one of the allowed namespaces.",
        }
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_pods",
                    "description": "List pods in an allowed namespace with readiness, status and restarts.",
                    "parameters": {
                        "type": "object",
                        "properties": {"namespace": namespace},
                        "required": ["namespace"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_resource",
                    "description": "Get one Kubernetes resource by kind and name (never Secrets).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "namespace": namespace,
                            "kind": {"type": "string", "description": "e.g. Pod, Deployment, Service"},
                            "name": {"type": "string"},
                        },
                        "required": ["namespace", "kind", "name"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_resources",
                    "description": "List resources of one kind (e.g. Pod, Deployment, Service) in an allowed namespace.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "namespace": namespace,
                            "kind": {"type": "string", "description": "e.g. Pod, Deployment, Service"},
                        },
                        "required": ["namespace", "kind"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "pod_logs",
                    "description": "Read recent container logs of one pod (bounded tail).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "namespace": namespace,
                            "pod": {"type": "string"},
                            "tail": {"type": "integer", "minimum": 1, "maximum": 500},
                        },
                        "required": ["namespace", "pod"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_events",
                    "description": "List recent Kubernetes events in an allowed namespace.",
                    "parameters": {
                        "type": "object",
                        "properties": {"namespace": namespace},
                        "required": ["namespace"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "top_pods",
                    "description": "Show CPU/memory usage of pods in an allowed namespace.",
                    "parameters": {
                        "type": "object",
                        "properties": {"namespace": namespace},
                        "required": ["namespace"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "namespace_metrics",
                    "description": "Query fixed Prometheus metrics (ready, restarts, memory, CPU, deployment replicas) for a namespace.",
                    "parameters": {
                        "type": "object",
                        "properties": {"namespace": namespace},
                        "required": ["namespace"],
                        "additionalProperties": False,
                    },
                },
            },
        ]
