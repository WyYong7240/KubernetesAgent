"""Run one real read-only collection without touching the database.

    python -m app.context.smoke --namespace social-network \
        --kind Deployment --name compose-post-service

This is a manual acceptance helper for PR4: it exercises the configured MCP and
Prometheus endpoints and prints only bounded, redacted evidence summaries.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from app.context.collector import ContextCollectionError, ContextCollector
from app.context.config import ContextSettings
from app.work_orders.handlers import ContextClaim


def _claim(settings: ContextSettings, namespace: str, kind: str, name: str) -> ContextClaim:
    now = datetime.now(UTC)
    payload = {
        "source": "manual-smoke",
        "external_event_id": f"smoke-{uuid4().hex[:8]}",
        "occurred_at": now.isoformat(),
        "automation_mode": "auto_triage",
        "scope": {
            "cluster": settings.cluster_id,
            "namespace": namespace,
            "workload": {"kind": kind, "name": name},
        },
        "root_cause": {"summary": "manual read-only collection smoke test", "confidence": None},
    }
    return ContextClaim(
        work_order_id=uuid4(),
        owner="smoke",
        generation=1,
        handler_key="fault-context-v1",
        queue_name="context",
        attempt_count=0,
        auto_retry_count=0,
        database_time=now,
        deadline=now + timedelta(seconds=settings.collect_timeout_seconds),
        event_payloads=(payload,),
        analysis_generation=0,
    )


async def main_async(args: argparse.Namespace) -> int:
    settings = ContextSettings.from_environment()
    if not settings.mcp_url or not settings.cluster_id:
        print("CONTEXT_MCP_URL and CONTEXT_CLUSTER_ID must be configured (see .env.example)", flush=True)
        return 2
    namespace = args.namespace or (settings.allowed_namespaces[0] if settings.allowed_namespaces else "")
    if not namespace:
        print("No namespace: pass --namespace or set CONTEXT_ALLOWED_NAMESPACES", flush=True)
        return 2
    if namespace not in settings.allowed_namespaces:
        settings = replace(settings, allowed_namespaces=settings.allowed_namespaces + (namespace,))
    collector = ContextCollector(settings)
    try:
        outcome = await collector.collect(_claim(settings, namespace, args.kind, args.name))
    except ContextCollectionError as error:
        print(
            json.dumps(
                {"result": "collection_error", "code": error.code, "retryable": error.retryable},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 1
    payload = outcome.payload
    print(
        json.dumps(
            {
                "result": "ok",
                "completeness": outcome.completeness.value,
                "context_hash": outcome.context_hash[:16],
                "target_uid": payload["target"].get("uid"),
                "policy_facts": payload.get("policy_facts"),
                "pods": payload["pods"].get("count"),
                "events": payload["events"].get("count"),
                "logs": [item.get("returned_lines") for item in payload.get("logs", [])],
                "metric_groups": len(payload.get("metrics", {}).get("queries", [])),
                "evidence": [
                    {"source": item["source"], "operation": item["operation"], "status": item["status"]}
                    for item in outcome.evidence
                ],
                "errors": outcome.errors,
                "payload_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
            },
            ensure_ascii=False,
            indent=1,
        ),
        flush=True,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default=None)
    parser.add_argument("--kind", default="Deployment")
    parser.add_argument("--name", required=True, help="Target workload name (e.g. compose-post-service)")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
