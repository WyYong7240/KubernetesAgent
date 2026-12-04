from __future__ import annotations

from dataclasses import dataclass
import os
from urllib.parse import urlsplit

from dotenv import dotenv_values

from app.core.config import PROJECT_ROOT


@dataclass(frozen=True)
class SecuritySettings:
    mode: str = "local"
    user_id: str = "local-owner"
    password_hash: str = ""
    roles: tuple[str, ...] = ("viewer", "operator", "admin", "approver")
    cluster: str = ""
    namespaces: tuple[str, ...] = ()
    origins: tuple[str, ...] = ()
    secure_cookie: bool = True
    session_seconds: int = 28800
    max_body_bytes: int = 524288
    service_token: str = ""
    service_actions: tuple[str, ...] = ("submit", "read", "cancel", "ensure")
    dagger_keys: tuple[tuple[str, str], ...] = ()
    dagger_window_seconds: int = 300

    @classmethod
    def from_environment(cls):
        values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
        cookie_flag = (values.get("AUTH_COOKIE_SECURE") or "true").lower()
        if cookie_flag not in {"true", "false"}:
            raise ValueError("AUTH_COOKIE_SECURE must be true or false")
        if values.get("AUTH_CLUSTER_ID") and values.get("CONTEXT_CLUSTER_ID") and values["AUTH_CLUSTER_ID"] != values["CONTEXT_CLUSTER_ID"]:
            raise ValueError("AUTH_CLUSTER_ID must match the connected CONTEXT_CLUSTER_ID")
        def items(key, default=""):
            return tuple(v.strip() for v in (values.get(key) or default).split(",") if v.strip())
        keys = []
        for entry in items("DAGGER_SIGNING_KEYS"):
            key, sep, secret = entry.partition(":")
            if not sep or not key or len(secret) < 32:
                raise ValueError("DAGGER_SIGNING_KEYS requires key-id:secret entries (secret >= 32 characters)")
            keys.append((key, secret))
        return cls(
            mode=values.get("AUTH_MODE") or "local",
            user_id=values.get("AUTH_USER_ID") or "local-owner",
            password_hash=values.get("AUTH_PASSWORD_HASH") or "",
            roles=items("AUTH_ROLES", "viewer,operator,admin,approver"),
            cluster=values.get("AUTH_CLUSTER_ID") or values.get("CONTEXT_CLUSTER_ID") or "",
            namespaces=items("AUTH_ALLOWED_NAMESPACES", values.get("CONTEXT_ALLOWED_NAMESPACES") or ""),
            origins=items("AUTH_ALLOWED_ORIGINS"),
            secure_cookie=cookie_flag == "true",
            session_seconds=int(values.get("AUTH_SESSION_SECONDS") or 28800),
            max_body_bytes=int(values.get("AUTH_MAX_BODY_BYTES") or 524288),
            service_token=values.get("AGENT_SERVICE_INTERNAL_TOKEN") or "",
            service_actions=items("AUTH_SERVICE_ACTIONS", "submit,read,cancel,ensure"),
            dagger_keys=tuple(keys),
            dagger_window_seconds=int(values.get("DAGGER_SIGNATURE_WINDOW_SECONDS") or 300),
        )

    def validate(self):
        if self.mode not in {"local", "development"}:
            raise ValueError("AUTH_MODE must be local or development")
        if not self.user_id or len(self.user_id) > 128:
            raise ValueError("Invalid AUTH_USER_ID")
        if not set(self.roles) <= {"viewer", "operator", "approver", "admin"}:
            raise ValueError("Invalid AUTH_ROLES")
        if not set(self.service_actions) <= {"submit", "read", "cancel", "ensure"}:
            raise ValueError("Invalid AUTH_SERVICE_ACTIONS")
        if not 60 <= self.session_seconds <= 86400 or not 1024 <= self.max_body_bytes <= 2097152:
            raise ValueError("Invalid auth session duration or request size")
        if not 30 <= self.dagger_window_seconds <= 900:
            raise ValueError("Invalid DAGGER signature window")
        if len(dict(self.dagger_keys)) != len(self.dagger_keys):
            raise ValueError("DAGGER key IDs must be unique")
        if any(not key or len(key) > 64 or not key.isascii() or not all(c.isalnum() or c in '-_' for c in key) or len(secret) < 32 for key, secret in self.dagger_keys):
            raise ValueError("Invalid DAGGER key configuration")
        for origin in self.origins:
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
                raise ValueError("AUTH_ALLOWED_ORIGINS must contain exact HTTP origins")
            if not self.secure_cookie and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("Non-loopback login requires secure cookies and HTTPS")
            if self.mode == "local" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"} and parsed.scheme != "https":
                raise ValueError("LAN login requires an HTTPS origin")
        if self.mode == "local":
            from app.security.passwords import valid_hash
            if not valid_hash(self.password_hash):
                raise ValueError("Initialize AUTH_PASSWORD_HASH with python -m app.security.bootstrap")
            if not self.cluster or not self.namespaces or "*" in self.namespaces:
                raise ValueError("Explicit cluster and namespace grants are required")
            if len(self.service_token) < 32:
                raise ValueError("AGENT_SERVICE_INTERNAL_TOKEN must have at least 32 characters")
            if not self.origins:
                raise ValueError("AUTH_ALLOWED_ORIGINS is required")
