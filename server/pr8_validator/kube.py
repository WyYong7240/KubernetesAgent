"""Bounded direct HTTPS transport; reload projected credentials on EVERY request."""
from __future__ import annotations

import base64
import http.client
import json
from pathlib import Path
import ssl
import time
from urllib.parse import urlencode, urlsplit

IDENTITY = "system:serviceaccount:k8sagentsystem:pr8-dry-run-validator"
MAX_RESPONSE = 2 * 1024 * 1024


class Rejected(Exception):
    def __init__(self, code, *, unavailable=False):
        self.code, self.unavailable = code, unavailable
        super().__init__(code)


def json_object(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_key")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    if not isinstance(value, dict):
        raise ValueError("object_required")
    return value


def projected_token(path, *, now=None, identity=IDENTITY):
    """Metadata is a local expiry guard, NOT JWT signature verification (API server does that)."""
    try:
        token = Path(path).read_text(encoding="ascii").strip()
        if len(token) > 16384 or any(c.isspace() for c in token):
            raise ValueError()
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError()
        claims = json_object(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        if (claims.get("sub") != identity or type(claims.get("exp")) is not int
                or claims["exp"] <= (time.time() if now is None else now) + 30):
            raise ValueError()
        return token
    except (OSError, ValueError, KeyError, UnicodeError):
        raise Rejected("projected_credential_unavailable", unavailable=True) from None


class KubeClient:
    def __init__(self, *, endpoint, ca_file, token_file, execution=False):
        url = urlsplit(endpoint)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("API server must be an operator-owned HTTPS origin")
        self.host, self.port = url.hostname, url.port or 443
        self.ca_file, self.token_file = ca_file, token_file
        self.execution = execution

    def request(self, method, path, *, deadline, query=None, body=None, missing=False,
                content_type="application/merge-patch+json"):
        # No proxy environment, redirects, kubeconfig, shell, retries or caller URLs.
        if method not in {"GET", "PATCH"} or not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("fixed_api_request_required")
        if content_type not in {"application/merge-patch+json", "application/strategic-merge-patch+json"}:
            raise ValueError("fixed_patch_type_required")
        required = {"fieldValidation": "Strict"} if self.execution else {"dryRun": "All", "fieldValidation": "Strict"}
        if method == "PATCH" and query != required and not (self.execution and query == {"dryRun":"All","fieldValidation":"Strict"}):
            raise ValueError("server_dry_run_required")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Rejected("validator_deadline", unavailable=True)
        connection = None
        try:
            token = projected_token(self.token_file, identity=("system:serviceaccount:k8sagentsystem:pr10-executor" if self.execution else IDENTITY))
            context = ssl.create_default_context(cafile=self.ca_file)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            connection = http.client.HTTPSConnection(self.host, self.port, context=context,
                                                    timeout=min(4, remaining))
            target = path + ("?" + urlencode(query) if query else "")
            data = None if body is None else json.dumps(body, allow_nan=False).encode()
            headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
                       "Connection": "close"}
            if data is not None:
                headers["Content-Type"] = content_type
            connection.request(method, target, body=data, headers=headers)
            response = connection.getresponse()
            raw = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Rejected("validator_deadline", unavailable=True)
                # A slow response cannot extend the job budget by sending one byte at a time.
                if response.fp and response.fp.raw:
                    response.fp.raw._sock.settimeout(min(4, remaining))
                block = response.read1(min(65536, MAX_RESPONSE + 1 - len(raw)))
                raw.extend(block)
                if len(raw) > MAX_RESPONSE:
                    raise Rejected("api_response_limit", unavailable=True)
                if not block:
                    break
            if response.status == 404 and missing:
                return None
            if response.status != 200:
                # Never return Kubernetes error messages: they can quote request data.
                code = {401: "api_unauthenticated", 403: "api_forbidden", 404: "target_missing",
                        409: "target_conflict", 422: "api_invalid"}.get(response.status, "api_unavailable")
                raise Rejected(code, unavailable=response.status >= 500 or response.status == 401)
            return json_object(raw)
        except Rejected:
            raise
        except (OSError, ValueError, http.client.HTTPException):
            raise Rejected("api_transport_unavailable", unavailable=True) from None
        finally:
            if connection is not None:
                connection.close()

    def get(self, path, *, deadline, missing=False):
        return self.request("GET", path, deadline=deadline, missing=missing)

    def listing(self, path, *, deadline):
        result = self.request("GET", path, deadline=deadline, query={"limit": "200"})
        items = result.get("items")
        if (not isinstance(items, list) or len(items) > 200
                or result.get("metadata", {}).get("continue")
                or any(not isinstance(item, dict) for item in items)):
            raise Rejected("facts_incomplete", unavailable=True)
        return sorted(items, key=lambda item: item.get("metadata", {}).get("name", ""))
