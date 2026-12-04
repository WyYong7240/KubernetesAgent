from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy import delete

from app.security.identity import Principal, current_principal
from app.security.models import IngressReceipt, record_security_event


def signature(secret, key_id, timestamp, request_id, body):
    message = f"v1\n{key_id}\n{timestamp}\n{request_id}\ndagger\n".encode() + body
    return "v1=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


async def verify_ingress(request, config):
    keys = dict(config.dagger_keys)
    if not keys:
        raise HTTPException(503, "DAGGER signing keys are not configured.")
    key_id = request.headers.get("x-dagger-key-id", "")
    timestamp = request.headers.get("x-dagger-timestamp", "")
    nonce = request.headers.get("x-dagger-request-id", "")
    provided = request.headers.get("x-dagger-signature", "")
    try:
        if len(timestamp) != 10 or not timestamp.isascii() or not timestamp.isdigit() or str(UUID(nonce)) != nonce:
            raise ValueError()
        if abs(time.time() - int(timestamp)) > config.dagger_window_seconds:
            raise ValueError()
    except ValueError:
        raise HTTPException(401, "Missing, invalid or expired DAGGER signature metadata.") from None
    body = await request.body()
    expected = signature(keys.get(key_id, "invalid-key"), key_id, timestamp, nonce, body)
    if key_id not in keys or not hmac.compare_digest(expected.encode(), provided.encode()):
        raise HTTPException(401, "Invalid DAGGER signature.")
    try:
        payload = json.loads(body)
        if payload.get("source", "").strip().lower() != "dagger":
            raise HTTPException(403, "Credential is only authorized for DAGGER.")
        scope = payload.get("scope") or {}
        if scope.get("cluster") != config.cluster or scope.get("namespace") not in config.namespaces:
            raise HTTPException(403, "DAGGER target scope is not authorized.")
    except (ValueError, AttributeError):
        raise HTTPException(422, "Invalid event envelope.") from None
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(503, "Ingress database unavailable.")
    try:
        async with factory() as session, session.begin():
            await session.execute(delete(IngressReceipt).where(IngressReceipt.received_at <
                datetime.now(UTC) - timedelta(seconds=config.dagger_window_seconds * 2 + 60)))
            # Receipt means admitted HTTP attempt, independent of eventual event insertion.
            # A sender retries with a fresh nonce and its stable external_event_id.
            session.add(IngressReceipt(request_id=nonce, body_hash=hashlib.sha256(body).hexdigest()))
            record_security_event(session, "dagger_request_admitted", "dagger", {"key_id": key_id, "ingress_request_id": nonce})
    except IntegrityError:
        raise HTTPException(409, "DAGGER request already received; retry with a fresh signed request ID.") from None
    identity = Principal("dagger", "service", (), config.cluster, config.namespaces)
    current_principal.set(identity)
    request.state.principal = identity
