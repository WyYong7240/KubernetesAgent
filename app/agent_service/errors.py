from __future__ import annotations


class DiagnosisModelError(RuntimeError):
    """Bounded model failure; ``code`` is persisted instead of model text."""

    def __init__(self, code: str):
        if not code or len(code) > 128 or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_." for character in code):
            raise ValueError("Model error codes must be lowercase letters, digits, dots or underscores")
        super().__init__(code)
        self.code = code


class ChatUnavailable(RuntimeError):
    """Chat is not configured (no model credentials) or the model call failed."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class DraftRejected(ValueError):
    """A proposed draft violates the read-only display contract."""


class EvidenceReferenceError(ValueError):
    """A diagnosis or draft cites evidence that is not in the context snapshot."""
