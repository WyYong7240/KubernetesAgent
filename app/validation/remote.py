"""Deployment-owned, bounded mTLS clients. No model-controlled destinations or credentials."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import ssl
from urllib.parse import urlsplit

import httpx

from app.agent_gateway.contracts import canonical_hash
from app.validation.contracts import StageResult, ValidationInput, require_pass_evidence

MAX_BYTES = 65536
SANDBOX_IMAGE = "sha256:d01f8b872299fad354932451fea7aaf22f8e9283b6b019e57081df5626b3554f"
IDENTITIES = {
    "sandbox": ("/v1/sandbox/validate", "pr8-sandbox-runner-1", "pr8-offline-1"),
    "dry_run": ("/v1/dry-run/validate", "pr8-cluster-validator-1", "pr8-fixed-dry-run-1"),
}
# A transport retry can recover the SAME remote job; it never authorizes re-execution.
RETRYABLE_ERRORS = frozenset({"sandbox_not_configured", "dry_run_not_configured",
    "adapter_transport_unavailable", "adapter_tls_unavailable", "adapter_timeout",
    "adapter_http_unavailable"})


@dataclass(frozen=True)
class RemoteEndpoint:
    stage: str
    url: str
    cert_dir: Path

    def __post_init__(self):
        if self.stage not in IDENTITIES:
            raise ValueError("Unknown validation stage")
        try:
            url = urlsplit(self.url)
            valid = (url.scheme == "https" and url.hostname and url.port != 0
                and url.path == IDENTITIES[self.stage][0] and not url.query and not url.fragment
                and url.username is None and url.password is None and self.url.isascii() and "\\" not in self.url
                and not any(c.isspace() or ord(c) < 32 for c in self.url))
        except ValueError:
            valid = False
        if not valid or not self.cert_dir.is_absolute():
            raise ValueError("Validation requires a fixed HTTPS stage URL and absolute certificate directory")

    def tls_context(self):
        context = ssl.create_default_context(cafile=str(self.cert_dir / "ca.crt"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(self.cert_dir / "client.crt"), str(self.cert_dir / "client.key"))
        return context


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate response key")
        result[key] = value
    return result


class HTTPSValidationAdapter:
    def __init__(self, endpoint: RemoteEndpoint, *, timeout_seconds=60):
        self.endpoint = endpoint
        self.timeout = timeout_seconds
        self._serial = asyncio.Lock()
        if not 0 < timeout_seconds <= 280:
            raise ValueError("Invalid HTTP validation timeout")

    def error(self, request, code, *, unavailable=True):
        return StageResult(validation_id=request.validation_id, attempt=request.attempt,
            stage=request.stage, binding_hash=request.binding["binding_hash"],
            outcome="unavailable" if unavailable else "failed", error_code=code,
            capability_version="https-adapter-1")

    async def validate(self, request: ValidationInput) -> StageResult:
        if (request.stage != self.endpoint.stage or request.attempt > 10000
                or canonical_hash({k: v for k, v in request.binding.items() if k != "binding_hash"})
                != request.binding.get("binding_hash")):
            return self.error(request, "adapter_input_invalid", unavailable=False)
        try:
            raw = request.model_dump_json().encode("utf-8")
            if len(raw) > MAX_BYTES:
                raise ValueError("Input exceeds protocol limit")
            # Includes queueing, connect, headers and body, even for a trickling peer.
            async with asyncio.timeout(self.timeout):
                async with self._serial:
                    try:
                        context = self.endpoint.tls_context()  # Reopen rotated client files each call.
                    except (OSError, ssl.SSLError, ValueError):
                        return self.error(request, "adapter_tls_unavailable")
                    async with httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False,
                            timeout=self.timeout, limits=httpx.Limits(max_connections=1)) as client:
                        async with client.stream("POST", self.endpoint.url, content=raw,
                                headers={"Content-Type": "application/json", "Accept-Encoding": "identity"}) as response:
                            if response.status_code in {429, 502, 503, 504}:
                                return self.error(request, "adapter_http_unavailable")
                            if (response.status_code != 200
                                    or response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                                    or response.headers.get("content-encoding", "identity") != "identity"):
                                raise ValueError("Invalid response envelope")
                            size = response.headers.get("content-length")
                            if size is not None and (not size.isdecimal() or int(size) > MAX_BYTES):
                                raise ValueError("Response exceeds protocol limit")
                            body = bytearray()
                            async for block in response.aiter_bytes(chunk_size=8192):
                                body.extend(block)
                                if len(body) > MAX_BYTES:
                                    raise ValueError("Response exceeds protocol limit")
            # Reject duplicates/NaN before strict schema parsing (UUID is a JSON string).
            json.loads(body, object_pairs_hook=unique_object,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Invalid JSON number")))
            result = StageResult.model_validate_json(bytes(body), strict=True)
            if (result.validation_id, result.attempt, result.stage, result.binding_hash) != (
                    request.validation_id, request.attempt, request.stage, request.binding["binding_hash"]):
                raise ValueError("Response binding mismatch")
            _, capability, tool = IDENTITIES[request.stage]
            if (result.capability_version != capability or result.tool_version != tool
                    or (request.stage == "sandbox" and result.image_digest != SANDBOX_IMAGE)):
                raise ValueError("Unreviewed remote identity")
            if result.outcome != "passed" and not result.error_code:
                raise ValueError("Missing failure reason")
            require_pass_evidence(result)
            if request.stage == "sandbox" and result.outcome == "passed" and result.evidence.get("cleanup_confirmed") is not True:
                raise ValueError("Sandbox cleanup was not confirmed")
            return result
        except (TimeoutError, httpx.TimeoutException):
            return self.error(request, "adapter_timeout")
        except (httpx.TransportError, OSError):
            return self.error(request, "adapter_transport_unavailable")
        except (ValueError, TypeError, RecursionError):
            return self.error(request, "adapter_response_invalid", unavailable=False)
