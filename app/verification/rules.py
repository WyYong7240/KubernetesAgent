"""Deterministic health decisions over trusted collector observations.

These contracts belong to the control plane, never to the model or public API.
Unknown evidence cannot establish health or authorize a compensating write.
"""
from datetime import datetime
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.policy.schemas import VerificationCondition


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class HealthPolicy(Contract):
    operation: Literal["deployment.scale_up", "deployment.restart", "deployment.resources", "deployment.rollback"]
    target_uid: str = Field(min_length=1)
    target_generation: int = Field(ge=1)
    target_replicas: int = Field(ge=1)
    # Service configuration must explicitly declare the required business signals.
    business_conditions: tuple[VerificationCondition, ...] = ()
    resource_conditions: tuple[VerificationCondition, ...] = ()
    window_seconds: int = Field(default=300, ge=300, le=3600)
    sample_interval_seconds: int = Field(default=30, ge=1, le=300)
    max_age_seconds: int = Field(default=60, ge=1, le=300)
    min_requests: int = Field(default=20, ge=1)

    @model_validator(mode="after")
    def valid_window(self):
        if self.sample_interval_seconds > self.max_age_seconds:
            raise ValueError("Sampling interval exceeds permitted evidence gap")
        if any(c.metric not in {"error_rate", "latency_p95_seconds"}
               or c.window_seconds > self.window_seconds for c in self.business_conditions):
            raise ValueError("Business conditions must fit the observation window")
        if any(c.metric not in {"deployment_available_replicas","pod_ready_ratio"}
               or c.window_seconds>self.window_seconds for c in self.resource_conditions):
            raise ValueError("Resource conditions must fit the observation window")
        return self


class Observation(Contract):
    collected_at: datetime
    source: str = Field(min_length=1, max_length=200)
    target_uid: str = Field(min_length=1)
    generation: int = Field(ge=1)
    observed_generation: int = Field(ge=0)
    spec_hash: str = Field(pattern="^[a-f0-9]{64}$")
    replicas: int = Field(ge=0)
    updated_replicas: int = Field(ge=0)
    total_replicas: int | None = Field(default=None,ge=0)
    ready_replicas: int = Field(ge=0)
    available_replicas: int = Field(ge=0)
    metrics: dict[str, float] = Field(default_factory=dict)
    requests: int = Field(default=0, ge=0)
    metrics_started_at: datetime | None = None
    metrics_ended_at: datetime | None = None
    alert_firing: bool | None = None
    revision: int | None = Field(default=None, ge=1)
    images: dict[str, str] = Field(default_factory=dict)
    image_independent_hash: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def aware_times(self):
        for value in (self.collected_at, self.metrics_started_at, self.metrics_ended_at):
            if value is not None and value.utcoffset() is None:
                raise ValueError("Observation timestamps must include timezone")
        if any(not math.isfinite(value) for value in self.metrics.values()):
            raise ValueError("Non-finite metric")
        if ("error_rate" in self.metrics and not 0 <= self.metrics["error_rate"] <= 1
            or "latency_p95_seconds" in self.metrics and self.metrics["latency_p95_seconds"] < 0):
            raise ValueError("Metric outside its physical range")
        if self.metrics_started_at and self.metrics_ended_at and self.metrics_started_at > self.metrics_ended_at:
            raise ValueError("Invalid metric time range")
        return self


class Verdict(Contract):
    outcome: Literal["healthy", "unhealthy", "insufficient"]
    reasons: tuple[str, ...]
    sample_count: int


def evaluate(policy: HealthPolicy, samples: list[Observation], *, started_at: datetime,
             now: datetime, applied_spec_hash: str) -> Verdict:
    """Require continuous, fresh evidence for a full policy window after application.

    A worker handles deadlines and retries separately. An unhealthy verdict is
    evidence of a failed check, not permission to compensate.
    """
    if now.utcoffset() is None or started_at.utcoffset() is None or now < started_at:
        raise ValueError("Invalid verification clock")
    from datetime import timedelta
    cutoff = max(started_at, now - timedelta(seconds=policy.window_seconds))
    rows = sorted((s for s in samples if s.collected_at >= cutoff), key=lambda s: s.collected_at)

    def result(outcome, *reasons):
        return Verdict(outcome=outcome, reasons=reasons, sample_count=len(rows))

    if not rows:
        return result("insufficient", "no_samples")
    if any(s.collected_at > now for s in rows):
        return result("insufficient", "future_sample")
    if any(s.target_uid != policy.target_uid or s.generation != policy.target_generation
           or s.spec_hash != applied_spec_hash for s in rows):
        return result("insufficient", "target_changed")
    if (now - rows[-1].collected_at).total_seconds() > policy.max_age_seconds:
        return result("insufficient", "stale_samples")
    for s in rows:
        if (s.observed_generation < policy.target_generation or s.replicas != policy.target_replicas
            or min(s.ready_replicas, s.available_replicas) < policy.target_replicas
            or (policy.operation != "deployment.scale_up" and (
                s.updated_replicas != policy.target_replicas or s.total_replicas != policy.target_replicas))):
            return result("unhealthy", "rollout_incomplete")
        for condition in policy.resource_conditions:
            value = (s.available_replicas if condition.metric=="deployment_available_replicas"
                     else s.ready_replicas/max(1,s.replicas))
            if not {"<":value<condition.threshold,"<=":value<=condition.threshold,">":value>condition.threshold,
                    ">=":value>=condition.threshold,"==":value==condition.threshold}[condition.operator]:
                return result("unhealthy","approved_resource_threshold_failed")
    # Availability alone cannot demonstrate business recovery.
    if not policy.business_conditions:
        return result("insufficient", "business_policy_missing")
    for s in rows:
        if s.alert_firing is None:
            return result("insufficient", "alert_unavailable")
        if s.alert_firing:
            return result("unhealthy", "original_alert_firing")
        if s.requests < policy.min_requests:
            return result("insufficient", "insufficient_traffic")
        for condition in policy.business_conditions:
            if (condition.metric not in s.metrics or s.metrics_started_at is None or s.metrics_ended_at is None
                or s.metrics_ended_at > s.collected_at
                or (s.collected_at - s.metrics_ended_at).total_seconds() > policy.max_age_seconds
                or (s.metrics_ended_at - s.metrics_started_at).total_seconds() < condition.window_seconds
                or s.metrics_started_at < started_at):
                return result("insufficient", "metric_unavailable_or_stale")
            value = s.metrics[condition.metric]
            passed = {"<": value < condition.threshold, "<=": value <= condition.threshold,
                      ">": value > condition.threshold, ">=": value >= condition.threshold,
                      "==": value == condition.threshold}[condition.operator]
            if not passed:
                return result("unhealthy", "business_threshold_failed")
    # Duplicate timestamps do not count as additional observations.
    times = sorted({s.collected_at for s in rows})
    if ((now - started_at).total_seconds() < policy.window_seconds
        or (times[0] - cutoff).total_seconds() > policy.sample_interval_seconds
        or (times[-1] - times[0]).total_seconds() < policy.window_seconds - policy.sample_interval_seconds
        or any((b - a).total_seconds() > policy.max_age_seconds for a, b in zip(times, times[1:]))
        or len(times) < math.ceil(policy.window_seconds / policy.sample_interval_seconds)):
        return result("insufficient", "observation_window_incomplete")
    return result("healthy", "continuous_health_confirmed")
