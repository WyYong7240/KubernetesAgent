from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import re
import time
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.security.auth import load_identity, principal
from app.security.identity import current_principal, current_request_id, order_scope_condition

logger = logging.getLogger("app.requests")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)


class SecurityMiddleware:
    def __init__(self, app, *, config, agent=False):
        self.app, self.config, self.agent = app, config, agent

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        config = self.config
        request = Request(scope)
        request_id = uuid4().hex
        request.state.request_id = request_id
        started = time.monotonic()
        status = 500
        identity_token = current_principal.set(None)
        trace_token = current_request_id.set(request_id)
        async def traced_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"].extend([(b"x-request-id", request_id.encode()),
                    (b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-store")])
            await send(message)
        try:
            config.validate()
            # Bound actual streamed bytes, including requests without Content-Length.
            chunks, size = [], 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                data = message.get("body", b"")
                size += len(data)
                if size > config.max_body_bytes:
                    raise HTTPException(413, "Request body exceeds the configured size limit.")
                chunks.append(data)
                if not message.get("more_body"):
                    break
            body = b"".join(chunks)
            delivered = False
            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()
            path = scope["path"]
            if config.mode == "development" and path != "/healthz" and request.method != "OPTIONS":
                host = scope.get("client", ("", 0))[0]
                try:
                    loopback = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    loopback = False
                hosts = {"localhost", "127.0.0.1", "::1"} | {urlsplit(origin).hostname for origin in config.origins}
                if not loopback or request.url.hostname not in hosts:
                    raise HTTPException(403, "Development identity requires an allowed loopback host.")
                if request.headers.get("origin") and request.headers["origin"] not in config.origins:
                    raise HTTPException(403, "Development origin is not allowed.")
            public = path in {"/healthz", "/api/v1/auth/login", "/api/v1/root-cause-events"}
            if path.startswith("/internal/"):
                if not self.agent:
                    raise HTTPException(404, "Not found.")
                token = request.headers.get("x-internal-service-token", "")
                if config.mode != "development" and (not token or not hmac.compare_digest(token.encode(), config.service_token.encode())):
                    raise HTTPException(401, "Invalid service identity.")
                identity = principal(config, service=True, development=config.mode == "development")
                action = "ensure" if path.endswith("/ensure") else "cancel" if path.endswith("/cancel") else "submit" if request.method == "POST" else "read"
                if config.mode != "development" and action not in config.service_actions:
                    raise HTTPException(403, "Service action is not authorized.")
                request.state.principal = identity
                current_principal.set(identity)
            elif not public and request.method != "OPTIONS":
                if config.mode == "development":
                    identity = principal(config, development=True)
                else:
                    identity = await load_identity(request, config)
                request.state.principal = identity
                current_principal.set(identity)
                if path.startswith("/api/") and not path.startswith("/api/v1/auth/"):
                    required = "admin" if path.endswith("/workflow-policy") else "viewer" if request.method == "GET" else "operator"
                    approval_read = request.method == "GET" and re.fullmatch(r"/api/v1/work-orders/[0-9a-fA-F-]{36}/approvals", path)
                    approval_decision = request.method == "POST" and re.fullmatch(r"/api/v1/work-orders/[0-9a-fA-F-]{36}/approvals/[0-9a-fA-F-]{36}/(approve|reject|revoke)", path)
                    if approval_decision:
                        required = "approver" if approval_decision[1] != "revoke" else "approval_revoker"
                    allowed = (("approver" in identity.roles or "operator" in identity.roles) if required == "approval_revoker"
                        else (required in identity.roles or (approval_read and "approver" in identity.roles)))
                    if not allowed:
                        raise HTTPException(403, "This action is not permitted.")
                    match = re.match(r"^/api/v1/work-orders/([0-9a-fA-F-]{36})(?:/|$)", path)
                    if match and not identity.development:
                        try:
                            order_id = UUID(match[1])
                        except ValueError:
                            raise HTTPException(404, "Work order not found.") from None
                        from app.db.models import WorkOrder
                        factory = getattr(request.app.state, "session_factory", None)
                        if factory is None:
                            raise HTTPException(503, "Database unavailable.")
                        async with factory() as session:
                            allowed = await session.scalar(select(WorkOrder.id).where(
                                WorkOrder.id == order_id, order_scope_condition()))
                        if allowed is None:
                            raise HTTPException(404, "Work order not found.")
            await self.app(scope, replay, traced_send)
        except HTTPException as error:
            await JSONResponse({"detail": error.detail}, status_code=error.status_code,
                               headers=error.headers)(scope, receive, traced_send)
        except ValueError:
            # Never return configured secrets or parsing exceptions in a response.
            await JSONResponse({"detail": "Security configuration is incomplete."}, status_code=503)(scope, receive, traced_send)
        finally:
            identity = current_principal.get()
            # Paths and query strings may contain user data; log route class only.
            logger.info(json.dumps({"event": "http_request", "request_id": request_id,
                "method": scope["method"], "status": status,
                "actor": identity.id if identity else None,
                "actor_type": identity.kind if identity else None,
                "elapsed_ms": round((time.monotonic() - started) * 1000)}))
            current_principal.reset(identity_token)
            current_request_id.reset(trace_token)
