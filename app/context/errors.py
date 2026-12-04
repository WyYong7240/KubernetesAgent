from __future__ import annotations


class AdapterError(RuntimeError):
    """Base class for bounded, redacted adapter failures."""


class AdapterUnavailable(AdapterError):
    """Transport-level failure; the same read-only call may succeed later."""


class AdapterRejected(AdapterError):
    """The remote side answered but refused the call (RBAC, unknown tool, 4xx)."""


class AdmissionError(RuntimeError):
    """Event scope or tool/resource kind is not admitted for read-only collection.

    These errors are never retried: retrying cannot authorize a namespace, cluster
    or tool that the operator did not configure.
    """

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
