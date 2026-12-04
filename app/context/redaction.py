from __future__ import annotations

import re
from typing import Any

from app.work_orders.service import redact_sensitive_values


# Logs and object dumps may carry credentials without a structured key, so a
# second pass redacts well-known textual shapes before anything is persisted.
TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-+/=]{10,}"), r"\1 [REDACTED]"),
    (
        re.compile(
            r"(?i)\b(authorization|proxy-authorization)\s*[:=]\s*(\S+)"
        ),
        r"\1: [REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b((?:api[_-]?key|access[_-]?key|secret|token|password|passwd)\s*[:=]\s*)"
            r"(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
)


def redact_text(value: str, *, max_chars: int | None = None) -> str:
    redacted = value
    for pattern, replacement in TOKEN_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    if max_chars is not None and len(redacted) > max_chars:
        redacted = redacted[:max_chars] + "\n...[truncated]"
    return redacted


def redact_context_value(value: Any) -> Any:
    """Field-level redaction for JSON structures plus text-level redaction for strings."""
    structured = redact_sensitive_values(value)
    if isinstance(structured, str):
        return redact_text(structured)
    if isinstance(structured, dict):
        return {key: redact_context_value(item) for key, item in structured.items()}
    if isinstance(structured, list):
        return [redact_context_value(item) for item in structured]
    return structured
