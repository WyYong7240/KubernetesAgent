"""Bounded, read-only Kubernetes and Prometheus health evidence."""
import asyncio
from datetime import UTC, datetime, timedelta
import math
import time
import ssl
import httpx
from app.operations.registry import digest
from app.verification.rules import Observation


class HealthCollector:
    def __init__(self, api):
        self.api = api

    async def collect(self, path, service):
        target = await asyncio.to_thread(self.api.get, path, deadline=time.monotonic()+8)
        now = datetime.now(UTC)
        # Prometheus rounds evaluation time to milliseconds. Request an exact
        # millisecond so rounding cannot look like a future response timestamp.
        now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
        # Each query is operator-owned and must aggregate to EXACTLY one series.
        # Empty vectors (including absent alerts) are unknown, never zero.
        values, stamps = {}, []
        verify = ssl.create_default_context(cafile=service.prometheus_ca_file) if service.prometheus_ca_file else True
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5, verify=verify) as client:
            for name, query in service.queries.items():
                async with client.stream("GET", service.prometheus_url.rstrip("/")+"/api/v1/query",
                                         params={"query":query,"time":f"{now.timestamp():.3f}"}) as response:
                    if response.status_code != 200:
                        raise ValueError("metrics_unavailable")
                    raw = bytearray()
                    async for block in response.aiter_bytes():
                        raw.extend(block)
                        if len(raw)>65536:
                            raise ValueError("metrics_response_limit")
                from server.pr8_validator.kube import json_object
                document = json_object(raw)
                data = document.get("data", {})
                if document.get("status") != "success" or data.get("resultType") != "vector" or len(data.get("result",[])) != 1:
                    raise ValueError("metrics_missing_or_ambiguous")
                stamp, value = data["result"][0]["value"]
                value = float(value)
                if not math.isfinite(value) or not now.timestamp()-60 <= float(stamp) <= now.timestamp():
                    raise ValueError("metrics_invalid_or_stale")
                values[name] = value
                stamps.append(datetime.fromtimestamp(float(stamp),UTC))
        if (values["requests"] < 0 or values["alert_firing"] not in {0,1}
            or not 0 <= values["source_age_seconds"] <= 60):
            raise ValueError("metrics_invalid")
        metadata, status = target["metadata"], target.get("status",{})
        from app.operations.templates import image_independent_hash
        revision = metadata.get("annotations", {}).get("deployment.kubernetes.io/revision", "")
        revision = int(revision) if isinstance(revision, str) and revision.isdigit() and 0 < int(revision) <= 2**31-1 else None
        # The configured requests query must cover this same longest metric window.
        seconds = service.metric_window_seconds
        end = min(stamps)
        return Observation(collected_at=datetime.now(UTC), source="kubernetes+prometheus",
            revision=revision, images={c["name"]: c["image"] for c in target["spec"].get("template", {}).get("spec", {}).get("containers", [])},
            image_independent_hash=image_independent_hash(target["spec"].get("template", {})),
            target_uid=metadata["uid"], generation=metadata["generation"],
            observed_generation=status.get("observedGeneration",0), spec_hash=digest(target["spec"]),
            replicas=target["spec"]["replicas"], updated_replicas=status.get("updatedReplicas",0),
            total_replicas=status.get("replicas"),
            ready_replicas=status.get("readyReplicas",0), available_replicas=status.get("availableReplicas",0),
            metrics={k:v for k,v in values.items() if k not in {"requests","alert_firing","source_age_seconds"}},
            requests=int(values["requests"]), alert_firing=bool(values["alert_firing"]),
            metrics_started_at=end-timedelta(seconds=seconds), metrics_ended_at=end)
