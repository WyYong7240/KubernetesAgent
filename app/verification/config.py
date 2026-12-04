"""Deployment-owned, exact-target health configuration. Never supplied by Agent/API."""
import os
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urlsplit
from pydantic import Field, model_validator
from dotenv import dotenv_values
from app.core.config import PROJECT_ROOT
from app.verification.rules import Contract, HealthPolicy
from app.policy.schemas import VerificationCondition
from server.pr8_validator.kube import json_object


class ServiceHealth(Contract):
    cluster: str = Field(min_length=1)
    namespace: Literal["k8sagentsystem"]
    target: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,252}$")
    prometheus_url: str
    prometheus_ca_file: str | None = None
    queries: dict[str, str]
    conditions: tuple[VerificationCondition, ...]
    metric_window_seconds: int = Field(default=60,ge=30,le=3600)
    window_seconds: int = Field(default=300, ge=300, le=3600)
    timeout_seconds: int = Field(default=600, ge=300, le=7200)
    interval_seconds: int = Field(default=30, ge=5, le=60)
    min_requests: int = Field(default=20, ge=1)

    @model_validator(mode="after")
    def validate_configuration(self):
        # The dispatcher can run on Windows while the sealed collector contract
        # names a Linux executor mount. Validate without rebasing that remote path.
        if self.prometheus_ca_file is not None and not (
            Path(self.prometheus_ca_file).is_absolute() or PurePosixPath(self.prometheus_ca_file).is_absolute()
        ):
            raise ValueError("Prometheus CA file must be an absolute deployment-owned path")
        u = urlsplit(self.prometheus_url)
        if (u.scheme != "https" or not u.hostname or u.username or u.password or u.query
            or u.fragment or u.path not in {"", "/"} or "\\" in self.prometheus_url):
            raise ValueError("Prometheus must be a fixed HTTPS origin")
        if not self.conditions or self.timeout_seconds < self.window_seconds * 2:
            raise ValueError("Business rules and enough observation budget are required")
        if (any(c.window_seconds!=self.metric_window_seconds for c in self.conditions)
            or self.timeout_seconds < self.window_seconds+self.metric_window_seconds+2*self.interval_seconds):
            raise ValueError("Metric and traffic queries must share a declared window and fit the deadline")
        required = {c.metric for c in self.conditions} | {"requests", "alert_firing", "source_age_seconds"}
        if set(self.queries) != required or any(not q or len(q)>4096 for q in self.queries.values()):
            raise ValueError("Queries must exactly cover business signals, traffic and original alert")
        HealthPolicy(operation="deployment.scale_up", target_uid="config", target_generation=1,
                     target_replicas=1, business_conditions=self.conditions, window_seconds=self.window_seconds)
        return self


def configured_service(run):
    values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
    filename = values.get("VERIFICATION_POLICY_FILE")
    if not filename:
        return None
    path = Path(filename)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    raw = path.read_bytes()
    if len(raw) > 65536:
        raise ValueError("Health policy too large")
    document = json_object(raw)
    if set(document) != {"schema_version", "services"} or type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ValueError("Unsupported health policy")
    services = [ServiceHealth.model_validate(s) for s in document["services"]]
    keys = [(s.cluster,s.namespace,s.target) for s in services]
    if len(keys) != len(set(keys)) or len(keys)>20:
        raise ValueError("Duplicate or excessive health service scopes")
    return next((s for s in services if (s.cluster,s.namespace,s.target) ==
                 (run.cluster,run.namespace,run.target_name)), None)


def execution_service(run):
    service=configured_service(run)
    if service is None:return None
    approved=tuple(VerificationCondition.model_validate(c) for c in run.binding["approval_binding"]["verification"])
    conditions=service.conditions+tuple(c for c in approved if c.metric in {"error_rate","latency_p95_seconds"})
    service=ServiceHealth.model_validate({**service.model_dump(mode="json"),
        "conditions":[c.model_dump(mode="json") for c in conditions]})
    HealthPolicy(operation=run.binding["approval_binding"]["validation_binding"]["operation_binding"]["operation_id"],
        target_uid=run.target_uid,target_generation=1,target_replicas=1,business_conditions=service.conditions,
        resource_conditions=tuple(c for c in approved if c.metric in {"deployment_available_replicas","pod_ready_ratio"}),
        window_seconds=service.window_seconds,sample_interval_seconds=service.interval_seconds)
    return service
