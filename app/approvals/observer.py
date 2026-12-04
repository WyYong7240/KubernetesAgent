import asyncio
from datetime import UTC, datetime
from app.context.config import ContextSettings
from app.context.collector import ContextCollector
from app.context.mcp import McpClient, McpToolRejected


class ObservationUnavailable(RuntimeError):
    pass


class TargetObserver:
    async def observe(self, binding):
        config = ContextSettings.from_environment()
        target = binding["validation_binding"]["snapshot"]["target"]
        spec = binding["validation_binding"]["command_spec"]
        if (not config.mcp_url or binding["validation_binding"]["cluster"] != config.cluster_id
            or not config.namespace_allowed(spec["namespace"]) or target["kind"] != "Deployment"):
            raise ObservationUnavailable("target_observation_unavailable")
        started = datetime.now(UTC)
        try:
            async with asyncio.timeout(10):
                async with McpClient(config.mcp_url, timeout=min(config.mcp_timeout_seconds, 10)) as client:
                    result = await client.call_tool("resources_get", {"apiVersion":"apps/v1", "kind":"Deployment",
                        "namespace":spec["namespace"], "name":spec["resource_name"]})
                    if result.is_error or result.truncated:
                        raise ValueError()
                    document = ContextCollector._parse_yaml(result.text)
                    metadata = document["metadata"]
                    if (document.get("kind") != "Deployment" or metadata["name"] != spec["resource_name"]
                        or metadata["namespace"] != spec["namespace"]):
                        raise ValueError()
                    return {"started_at":started.isoformat(), "uid":metadata["uid"],
                        "resource_version":metadata["resourceVersion"]}
        except McpToolRejected as error:
            if error.not_found:
                return {"started_at":started.isoformat(), "uid":None, "resource_version":None}
            raise ObservationUnavailable("target_observation_unavailable") from None
        except Exception:
            raise ObservationUnavailable("target_observation_unavailable") from None
