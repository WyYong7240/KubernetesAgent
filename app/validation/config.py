"""Validation scope is narrower than diagnostic collection scope."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from dotenv import dotenv_values
from app.core.config import PROJECT_ROOT
from app.context.config import _namespaces

if TYPE_CHECKING:
    from app.validation.remote import RemoteEndpoint


@dataclass(frozen=True)
class ValidationSettings:
    sandbox: RemoteEndpoint | None = None
    dry_run: RemoteEndpoint | None = None
    http_timeout: float = 60
    worker_timeout: float = 70
    lease_seconds: float = 100

    @classmethod
    def from_environment(cls, values=None):
        from app.validation.remote import RemoteEndpoint
        values = values if values is not None else {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
        endpoints = {}
        for stage, prefix in (("sandbox", "VALIDATION_SANDBOX"), ("dry_run", "VALIDATION_DRY_RUN")):
            url, directory = values.get(prefix + "_URL"), values.get(prefix + "_CERT_DIR")
            if bool(url) != bool(directory):
                raise ValueError(prefix + " requires both URL and CERT_DIR")
            endpoints[stage] = RemoteEndpoint(stage, url, Path(directory)) if url else None
        http, worker, lease = (float(values.get(key) or default) for key, default in (
            ("VALIDATION_HTTP_TIMEOUT_SECONDS", 60), ("VALIDATION_WORKER_TIMEOUT_SECONDS", 70),
            ("VALIDATION_LEASE_SECONDS", 100)))
        if not 0 < http <= 280 or not http < worker < lease <= 300 or worker - http < 5 or lease - worker < 10:
            raise ValueError("Require HTTP <= 280 and HTTP < worker < lease <= 300, with 5s/10s margins")
        return cls(**endpoints, http_timeout=http, worker_timeout=worker, lease_seconds=lease)

    def worker(self, sessions):
        from app.validation.remote import HTTPSValidationAdapter
        from app.validation.worker import ValidationWorker
        return ValidationWorker(sessions,
            sandbox=HTTPSValidationAdapter(self.sandbox, timeout_seconds=self.http_timeout) if self.sandbox else None,
            dry_run=HTTPSValidationAdapter(self.dry_run, timeout_seconds=self.http_timeout) if self.dry_run else None,
            timeout_seconds=self.worker_timeout, lease_seconds=self.lease_seconds)


def scope_allowed(cluster: str, namespace: str) -> bool:
    values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
    namespaces = _namespaces(values.get("VALIDATION_ALLOWED_NAMESPACES", "k8sagentsystem"))
    return (bool(cluster) and cluster == (values.get("VALIDATION_CLUSTER_ID") or values.get("CONTEXT_CLUSTER_ID"))
            and namespace in namespaces)
