from fastapi.testclient import TestClient

from app.core.security import Role, create_access_token, decode_access_token
from app.main import app

client = TestClient(app)


def test_docs_available() -> None:
    res = client.get("/docs")
    assert res.status_code == 200


def test_health_endpoint_shape() -> None:
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert "status" in body
    assert "postgres" in body
    assert "redis" in body


def test_jwt_roundtrip() -> None:
    token = create_access_token("user-123", Role.RIDER)
    payload = decode_access_token(token)
    assert payload["sub"] == "user-123"
    assert payload["role"] == "rider"
