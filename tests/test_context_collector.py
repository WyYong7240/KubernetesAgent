"""Collector behaviour with simulated adapters: caps, partial evidence, redaction, admission."""

from datetime import UTC, datetime, timedelta

import pytest

from app.context.collector import ContextCollectionError, ContextCollector
from app.context.config import ContextSettings
from app.context.errors import AdapterUnavailable
from app.context.mcp import McpResult, McpToolRejected
from app.work_orders.handlers import ContextClaim


TARGET_YAML = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: compose-post-service
  namespace: social-network
  uid: 513c7722-d84a-469b-a231-5bc6503df03f
  resourceVersion: "55997826"
  creationTimestamp: "2026-05-18T07:14:45Z"
  labels:
    service: compose-post-service
spec:
  replicas: 4
  strategy:
    type: RollingUpdate
  selector:
    matchLabels:
      service: compose-post-service
  template:
    metadata:
      labels:
        service: compose-post-service
    spec:
      containers:
      - name: compose-post-service
        image: docker.io/deathstarbench/social-network-microservices:latest
status:
  replicas: 4
  readyReplicas: 4
  availableReplicas: 4
"""

PODS_TABLE = """NAMESPACE        APIVERSION   KIND   NAME                               READY   STATUS    RESTARTS   AGE   IP             NODE    NOMINATED NODE   READINESS GATES   LABELS
social-network   v1           Pod    compose-post-service-84f6bf56b8-2vgrp   2/2     Running   0          156d  10.60.25.193   node11  <none>           <none>            service=compose-post-service
social-network   v1           Pod    other-service-6d9f-aaaa               1/1     Running   1          12d   10.60.28.12    node3   <none>           <none>            service=other-service
"""


class FakeMcp:
    def __init__(self, responses: dict[str, str], *, connect_error: Exception | None = None, errors: dict[str, Exception] | None = None):
        self.responses = responses
        self.connect_error = connect_error
        self.errors = errors or {}
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    async def connect(self) -> None:
        if self.connect_error is not None:
            raise self.connect_error

    async def close(self) -> None:
        self.closed = True

    async def call_tool(self, name: str, arguments: dict | None = None) -> McpResult:
        self.calls.append((name, arguments or {}))
        if name in self.errors:
            raise self.errors[name]
        key = "namespace_get" if name == "resources_get" and arguments.get("kind") == "Namespace" else name
        if name == "resources_list":
            key = "hpa_list" if arguments.get("kind") == "HorizontalPodAutoscaler" else "pdb_list"
        return McpResult(text=self.responses[key], is_error=False)


class FakePrometheus:
    def __init__(self, *, fail: Exception | None = None, values=None):
        self.fail = fail
        self.values = values if values is not None else [{"metric": {"pod": "p1"}, "value": [1, "1"]}]

    async def server_time(self) -> datetime:
        return datetime(2026, 10, 21, 12, 0, tzinfo=UTC)

    async def instant(self, query: str):
        if self.fail is not None:
            raise self.fail
        return self.values

    async def query_range(self, query: str, *, start: datetime, end: datetime, step_seconds: int):
        if self.fail is not None:
            raise self.fail
        return [{"metric": {}, "values": [[1, "1"], [2, "2"]]}]


def settings(**overrides) -> ContextSettings:
    values = {
        "mcp_url": "https://mcp.example/mcp",
        "prometheus_url": "https://prom.example",
        "cluster_id": "cluster-test",
        "allowed_namespaces": ("social-network",),
    }
    values.update(overrides)
    return ContextSettings(**values)


def claim(*, scope=None, deadline_seconds: float = 30, attempt: int = 0, generation: int = 0) -> ContextClaim:
    now = datetime.now(UTC)
    payload = {
        "source": "dagger",
        "external_event_id": "evt-1",
        "occurred_at": "2026-10-21T12:00:00+00:00",
        "automation_mode": "auto_triage",
        "scope": scope
        or {
            "cluster": "cluster-test",
            "namespace": "social-network",
            "workload": {"kind": "Deployment", "name": "compose-post-service"},
        },
        "root_cause": {"summary": "connection pool exhausted", "confidence": 0.87},
    }
    return ContextClaim(
        work_order_id=__import__("uuid").uuid4(),
        owner="worker-a",
        generation=1,
        handler_key="fault-context-v1",
        queue_name="context",
        attempt_count=attempt,
        auto_retry_count=0,
        database_time=now,
        deadline=now + timedelta(seconds=deadline_seconds),
        event_payloads=(payload,),
        analysis_generation=generation,
    )


def responses(**overrides) -> dict[str, str]:
    data = {
        "resources_get": TARGET_YAML,
        "pods_list_in_namespace": PODS_TABLE,
        "events_list": "# No events found\n",
        "pods_top": "NAMESPACE   NAME   CPU   MEMORY\n",
        "pods_log": "2026-10-21 starting service\n",
        "namespace_get": 'kind: Namespace\nmetadata:\n  name: social-network\n  labels:\n    ops-agent.io/enrolled: "true"\n',
        "hpa_list": "kind: List\nitems: []\n",
        "pdb_list": "kind: List\nitems: []\n",
    }
    data.update(overrides)
    return data


def collector(mcp, prom=None, **overrides) -> ContextCollector:
    return ContextCollector(
        settings(**overrides),
        mcp_factory=lambda: mcp,
        prometheus_factory=(lambda: prom) if prom is not None else None,
    )


async def test_complete_collection_summarizes_evidence():
    mcp = FakeMcp(responses())
    outcome = await collector(mcp, FakePrometheus()).collect(claim())

    assert outcome.completeness.value == "complete"
    assert outcome.scope.kind == "Deployment"
    assert outcome.payload["target"]["uid"] == "513c7722-d84a-469b-a231-5bc6503df03f"
    assert outcome.payload["target"]["status"]["ready_replicas"] == 4
    assert outcome.payload["pods"]["count"] == 2
    assert outcome.payload["events"]["count"] == 0
    assert [log["pod"] for log in outcome.payload["logs"]] == ["compose-post-service-84f6bf56b8-2vgrp"]
    assert outcome.payload["metrics"]["queries"][0]["status"] == "ok"
    assert outcome.errors == []
    assert mcp.closed is True
    assert {item["source"] for item in outcome.evidence} == {"k8s_mcp", "prometheus"}
    assert any(item["status"] == "empty" for item in outcome.evidence)


async def test_prometheus_outage_keeps_partial_context():
    mcp = FakeMcp(responses())
    outcome = await collector(mcp, FakePrometheus(fail=AdapterUnavailable("prometheus_timeout"))).collect(claim())

    assert outcome.completeness.value == "partial"
    assert any(error["code"] == "prometheus_timeout" for error in outcome.errors)
    # Evidence records the missing source instead of pretending the metric was healthy.
    assert any(item["status"] == "error" and item["source"] == "prometheus" for item in outcome.evidence)
    assert outcome.payload["metrics"]["queries"][0]["status"] == "error"
    assert outcome.payload["metrics"]["queries"][1]["status"] == "skipped"


async def test_missing_target_is_terminal_and_not_retryable():
    mcp = FakeMcp(responses(), errors={"resources_get": McpToolRejected('deployments "compose-post-service" not found')})
    with pytest.raises(ContextCollectionError) as error:
        await collector(mcp, FakePrometheus()).collect(claim())
    assert error.value.code == "target_not_found"
    assert error.value.retryable is False


async def test_unreachable_mcp_is_retryable():
    mcp = FakeMcp(responses(), connect_error=AdapterUnavailable("mcp_timeout"))
    with pytest.raises(ContextCollectionError) as error:
        await collector(mcp, FakePrometheus()).collect(claim())
    assert error.value.code == "mcp_timeout"
    assert error.value.retryable is True


async def test_unadmitted_cluster_never_calls_adapters():
    mcp = FakeMcp(responses())
    with pytest.raises(ContextCollectionError) as error:
        await collector(mcp, FakePrometheus()).collect(
            claim(scope={"cluster": "prod-other", "namespace": "social-network", "workload": {"kind": "Deployment", "name": "x"}})
        )
    assert error.value.code == "scope_cluster_not_admitted"
    assert mcp.calls == []


async def test_expired_deadline_is_reported_without_calls():
    mcp = FakeMcp(responses())
    with pytest.raises(ContextCollectionError) as error:
        await collector(mcp, FakePrometheus()).collect(claim(deadline_seconds=-5))
    assert error.value.code == "collection_timeout"
    assert error.value.retryable is True


async def test_log_text_is_redacted():
    mcp = FakeMcp(
        responses(pods_log="Authorization: Bearer abcdefghijklmnopqrstuvwxyz\npassword=hunter2\nnormal line\n")
    )
    outcome = await collector(mcp, FakePrometheus()).collect(claim())
    text = "".join(item["text"] for item in outcome.payload["logs"])
    assert "abcdefghijklmnopqrstuvwxyz" not in text
    assert "hunter2" not in text
    assert "[REDACTED]" in text


async def test_payload_budget_drops_raw_logs_first():
    huge = "x" * 200_000
    mcp = FakeMcp(responses(pods_log=huge))
    outcome = await collector(mcp, FakePrometheus(), max_payload_bytes=4096).collect(claim())
    assert "logs_omitted" in outcome.payload["missing"] or not outcome.payload["logs"]
    assert outcome.completeness.value == "partial"


async def test_context_hash_is_stable_for_identical_evidence():
    frozen = datetime.now(UTC)
    a = collector(FakeMcp(responses()), FakePrometheus())
    b = collector(FakeMcp(responses()), FakePrometheus())
    a._now = b._now = lambda: frozen
    # Duration is part of the exact evidence hash. Identical-evidence fixtures
    # must also fix measured transport timings, rather than relying on sub-ms calls.
    for instance in (a, b):
        original = instance._attempt
        async def deterministic_attempt(*args, _original=original, **kwargs):
            attempt = await _original(*args, **kwargs)
            attempt.duration_ms = 0
            return attempt
        instance._attempt = deterministic_attempt
    first = await a.collect(claim())
    second = await b.collect(claim())
    assert first.context_hash == second.context_hash
    assert len(first.context_hash) == 64


async def test_selector_prevents_prefix_collision_and_keeps_target_before_caps():
    table = PODS_TABLE.replace(
        "compose-post-service-84f6bf56b8-2vgrp", "compose-post-service-worker-aaa"
    ).replace("service=compose-post-service", "service=compose-post-service-worker")
    table += PODS_TABLE.splitlines()[1].replace("compose-post-service-84f6bf56b8-2vgrp", "unrelated-name-owned-by-target") + "\n"
    mcp = FakeMcp(responses(pods_list_in_namespace=table))
    outcome = await collector(mcp, FakePrometheus(), max_pods=1).collect(claim())
    assert outcome.payload["pods"]["items"][0]["name"] == "unrelated-name-owned-by-target"
    assert [log["pod"] for log in outcome.payload["logs"]] == ["unrelated-name-owned-by-target"]
    assert all(args["name"] != "compose-post-service-worker-aaa" for tool, args in mcp.calls if tool == "pods_log")


async def test_missing_pod_labels_degrades_without_guessing_log_ownership():
    table = "\n".join(line.rsplit(None, 1)[0] for line in PODS_TABLE.splitlines())
    mcp = FakeMcp(responses(pods_list_in_namespace=table))
    outcome = await collector(mcp, FakePrometheus()).collect(claim())
    assert outcome.completeness.value == "partial"
    assert "pod_membership_unverified" in outcome.payload["missing"]
    assert outcome.payload["logs"] == []
    assert not any(tool == "pods_log" for tool, _ in mcp.calls)


@pytest.mark.parametrize("expression,expected", [
    ({"key": "tier", "operator": "In", "values": ["api"]}, True),
    ({"key": "tier", "operator": "NotIn", "values": ["api"]}, False),
    ({"key": "tier", "operator": "Exists"}, True),
    ({"key": "other", "operator": "DoesNotExist"}, True),
    ({"key": "tier", "operator": "Unknown"}, False),
])
def test_label_selector_expressions(expression, expected):
    from app.context.admission import TargetScope
    payload = {"target": {"spec": {"selector": {"matchExpressions": [expression]}}}}
    assert ContextCollector._pod_matches(TargetScope("test", "social-network", "Deployment", "api"), payload,
                                         {"name": "pod", "labels": {"tier": "api"}}) is expected
