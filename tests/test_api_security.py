from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


VALID_EVENT = {
    "schema_version": "1.0",
    "source": "dagger",
    "external_event_id": "event-001",
    "occurred_at": "2026-10-19T00:00:00Z",
    "scope": {"cluster": "prod-cn-01", "namespace": "payments"},
    "root_cause": {"summary": "connection pool exhausted", "confidence": 0.87},
}


def test_production_dagger_endpoint_requires_secret_configuration() -> None:
    app = create_app(Settings(environment="production"))
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        response = client.post("/api/v1/root-cause-events", json=VALID_EVENT)

    assert response.status_code == 503


def test_invalid_dagger_signature_is_rejected_before_database_access() -> None:
    app = create_app(Settings(environment="production", dagger_webhook_secret="expected-secret"))
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        response = client.post(
            "/api/v1/root-cause-events",
            json=VALID_EVENT,
            headers={"X-Dagger-Signature": "sha256=not-a-valid-signature"},
        )

    assert response.status_code == 401


def test_health_endpoint_does_not_require_database() -> None:
    app = create_app(Settings())
    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_cors_is_explicit_and_supports_workbench_action_headers() -> None:
    app = create_app(Settings(cors_origins=("http://localhost:5173",)))
    with TestClient(app) as client:
        headers = {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-csrf-token"}
        allowed = client.options("/api/v1/work-orders/example/trigger", headers=headers)
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
        rejected = client.options("/api/v1/work-orders/example/trigger", headers={**headers, "Origin": "http://untrusted.test"})
        assert rejected.status_code == 400
        assert "access-control-allow-origin" not in rejected.headers
    with TestClient(create_app(Settings())) as client:
        assert "access-control-allow-origin" not in client.get("/healthz", headers={"Origin": "http://localhost:5173"}).headers
