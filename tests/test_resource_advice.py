from copy import deepcopy
from datetime import UTC, datetime, timedelta
import pytest
from app.operations.resource_advice import recommend


def evidence():
    now = datetime.now(UTC).replace(microsecond=0)
    start = now - timedelta(hours=1)
    history = {"start": start.isoformat(), "end": now.isoformat(), "step_seconds": 60}
    for name, value in (("cpu", .2), ("memory", 100 * 2**20)):
        history[name] = {"status": "ok", "series": [{"metric": {"pod": "api-1", "container": "web"},
            "values": [[start.timestamp() + i*60, str(value)] for i in range(61)]}]}
    payload = {"target": {"kind": "Deployment", "uid": "uid", "spec": {"containers": [{"name": "web", "resources": {
        "requests": {"cpu": "100m", "memory": "64Mi"}, "limits": {"cpu": "1", "memory": "256Mi"}}}]}},
        "pods": {"items": [{"name": "api-1", "target_match": True}]}, "metrics": {"resource_history": history}}
    return payload, now


def test_advice_preserves_existing_limits_and_has_field_evidence():
    payload, now = evidence()
    result = recommend(payload, now=now)
    item = result["items"][0]
    assert result["status"] == "review_required" and not result["executable"]
    assert item["proposed"] == {"requests": {"cpu": "250m", "memory": "125Mi"}, "limits": {"cpu": "1000m", "memory": "256Mi"}}
    assert item["evidence"]["cpu_samples"] == 61


@pytest.mark.parametrize("case", ["stale", "future", "short", "gap", "nan", "negative", "duplicate", "wrong_pod", "extra_pod", "truncated", "missing_resources", "bad_quantity"])
def test_bad_evidence_never_produces_numeric_advice(case):
    p, now = evidence()
    history = p["metrics"]["resource_history"]
    points = history["cpu"]["series"][0]["values"]
    if case == "stale": now += timedelta(minutes=3)
    if case == "future": now -= timedelta(seconds=1)
    if case == "short": history["start"] = (now - timedelta(minutes=10)).isoformat()
    if case == "gap": del points[5:10]
    if case == "nan": points[5][1] = "NaN"
    if case == "negative": points[5][1] = "-1"
    if case == "duplicate": history["cpu"]["series"].append(deepcopy(history["cpu"]["series"][0]))
    if case == "wrong_pod": history["cpu"]["series"][0]["metric"]["pod"] = "other"
    if case == "extra_pod": p["pods"]["items"].append({"name": "api-2", "target_match": True})
    if case == "truncated": p["missing"] = ["pods_truncated"]
    if case == "missing_resources": p["target"]["spec"]["containers"][0].pop("resources")
    if case == "bad_quantity": p["target"]["spec"]["containers"][0]["resources"]["requests"]["cpu"] = "unknown"
    result = recommend(p, now=now)
    assert result["status"] == "insufficient_evidence"
    assert not any(i["proposed"] for i in result["items"])


async def test_collector_records_container_history_and_configuration():
    from types import SimpleNamespace
    from app.context.collector import ContextCollector, EvidenceRecorder
    from app.context.config import ContextSettings
    payload, now = evidence()
    queries = []
    class Prometheus:
        async def query_range(self, query, *, start, end, step_seconds):
            queries.append(query)
            value = .2 if "cpu_usage" in query else 100 * 2**20
            return [{"metric":{"pod":"api-1","container":"web"},"values":[
                [start.timestamp()+i*step_seconds,str(value)] for i in range(61)]}]
    collector = ContextCollector(ContextSettings(), now=lambda:now)
    await collector._collect_resource_history(Prometheus(), SimpleNamespace(namespace="test"), EvidenceRecorder(), [],
        payload, now+timedelta(seconds=25), now)
    result = recommend(payload, now=now)
    assert result["status"] == "review_required"
    import json, re
    assert all('pod=~' + json.dumps(re.escape('api-1')) in q for q in queries)
    assert collector._resource_configuration({"resources":{"requests":{"cpu":"1","secret":"hidden"}}}) == {
        "requests":{"cpu":"1"},"limits":{}}
