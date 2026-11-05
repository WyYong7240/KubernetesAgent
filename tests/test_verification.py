"""PR11 deterministic rules; these tests do not claim live health integration."""
from datetime import UTC, datetime, timedelta
import pytest
from pydantic import ValidationError
from app.policy.schemas import VerificationCondition
from app.verification.rules import HealthPolicy, Observation, evaluate
from app.verification.recovery import compensation_decision

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)
START = NOW - timedelta(seconds=600)
HASH = "a" * 64


def policy(**changes):
    return HealthPolicy(operation="deployment.scale_up", target_uid="uid", target_generation=2,
                        target_replicas=3, business_conditions=(VerificationCondition(
                            metric="error_rate", operator="<=", threshold=.01, window_seconds=30),), **changes)


def observations():
    return [Observation(collected_at=NOW-timedelta(seconds=seconds), source="trusted-test-collector",
                        target_uid="uid", generation=2, observed_generation=2, spec_hash=HASH,
                        replicas=3, updated_replicas=3, total_replicas=3, ready_replicas=3, available_replicas=3,
                        requests=100, alert_firing=False, metrics={"error_rate":.001},
                        metrics_started_at=NOW-timedelta(seconds=seconds+30),
                        metrics_ended_at=NOW-timedelta(seconds=seconds))
            for seconds in range(300, -1, -30)]


def verdict(rows, p=None):
    return evaluate(p or policy(), rows, started_at=START, now=NOW, applied_spec_hash=HASH)


def test_continuous_health_and_restart_rollout():
    assert verdict(observations()).outcome == "healthy"
    rows = observations()
    rows[-1] = rows[-1].model_copy(update={"updated_replicas":2})
    p = policy().model_copy(update={"operation":"deployment.restart"})
    assert verdict(rows, p).reasons == ("rollout_incomplete",)
    assert verdict(observations(),p).outcome=="healthy"
    rows=observations()
    rows[-1]=rows[-1].model_copy(update={"total_replicas":4})
    assert verdict(rows,p).outcome=="unhealthy"


@pytest.mark.parametrize("change,reason", [
    ({"target_uid":"replacement"}, "target_changed"),
    ({"generation":3}, "target_changed"),
    ({"spec_hash":"b"*64}, "target_changed"),
    ({"requests":0}, "insufficient_traffic"),
    ({"metrics":{}}, "metric_unavailable_or_stale"),
    ({"alert_firing":None}, "alert_unavailable"),
    ({"alert_firing":True}, "original_alert_firing"),
    ({"metrics":{"error_rate":.1}}, "business_threshold_failed"),
    ({"available_replicas":2}, "rollout_incomplete"),
    ({"metrics_ended_at":NOW-timedelta(seconds=90)}, "metric_unavailable_or_stale"),
])
def test_evidence_failures(change, reason):
    rows = observations()
    rows[-1] = rows[-1].model_copy(update=change)
    assert verdict(rows).reasons == (reason,)
    assert verdict(rows).outcome != "healthy"


def test_empty_duplicate_gaps_and_stale_are_not_success():
    assert verdict([]).outcome == "insufficient"
    rows = observations()
    assert verdict([rows[-1]]*20).outcome == "insufficient"
    assert verdict(rows[:2]+rows[6:]).outcome == "insufficient"
    assert verdict(rows[:-3]).reasons == ("stale_samples",)
    assert verdict(rows, policy().model_copy(update={"business_conditions":()})).outcome == "insufficient"


def test_future_pre_execution_metrics_and_invalid_contracts():
    rows = observations()
    assert evaluate(policy(), rows, started_at=NOW-timedelta(seconds=100), now=NOW,
                    applied_spec_hash=HASH).outcome == "insufficient"
    rows[-1] = rows[-1].model_copy(update={"collected_at":NOW+timedelta(seconds=1)})
    assert verdict(rows).reasons == ("future_sample",)
    with pytest.raises(ValidationError):
        Observation.model_validate({**observations()[0].model_dump(), "metrics":{"error_rate":float("nan")}})
    with pytest.raises(ValidationError):
        policy(window_seconds=30)
    for metrics in ({"error_rate":-.1}, {"error_rate":1.1}, {"latency_p95_seconds":-1}):
        with pytest.raises(ValidationError):
            Observation.model_validate({**observations()[0].model_dump(), "metrics":metrics})


def recovery(**changes):
    values = dict(operation="deployment.scale_up", execution_status="APPLIED",
                  grant={"kind":"restore_pre_execution_replicas", "baseline_replicas":2,
                         "max_attempts":1, "expires_at":(NOW+timedelta(seconds=60)).isoformat()},
                  now=NOW, attempts=0, target_uid="uid", current_uid="uid", applied_spec_hash=HASH,
                  current_spec_hash=HASH, scope_permitted=True, reverse_dry_run_passed=True)
    return compensation_decision(**(values | changes))


def test_compensation_requires_exact_grant_and_all_guards():
    assert recovery() == "eligible_for_executor_recheck"
    for changes in ({"operation":"deployment.restart"}, {"execution_status":"UNKNOWN"},
                    {"grant":{"kind":"none"}}, {"attempts":1}, {"current_uid":"replacement"},
                    {"current_spec_hash":"b"*64}, {"scope_permitted":False},
                    {"reverse_dry_run_passed":False}, {"now":NOW+timedelta(seconds=60)}):
        assert recovery(**changes).startswith("manual:")
