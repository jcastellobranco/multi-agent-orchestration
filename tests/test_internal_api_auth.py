"""Security regression tests: the internal agent API fails closed (#1)."""
import pytest
from fastapi.testclient import TestClient

from agent_workflows import internal_api
from agent_workflows.api import app

TENANT = "11111111-1111-4111-8111-111111111111"
KEY = "k" * 40
URL = "/internal/v1/execute"
PAYLOAD = {"question": "hello", "tenant_id": TENANT}


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("ATLAS_AGENT_SERVICE_KEY", KEY)
    monkeypatch.setenv("ATLAS_AGENT_TENANT_ID", TENANT)


@pytest.fixture
def tools_must_not_run(monkeypatch):
    async def fail(_steps):
        raise AssertionError("tools ran for a rejected request")

    monkeypatch.setattr(internal_api, "run_mcp_plan", fail)


@pytest.mark.usefixtures("configured", "tools_must_not_run")
@pytest.mark.parametrize("headers", [
    {},
    {"x-atlas-service-key": ""},
    {"x-atlas-service-key": "wrong-" + KEY},
    {"x-atlas-service-key": KEY[:-1]},
], ids=["missing", "empty", "wrong", "prefix"])
def test_rejects_missing_or_incorrect_service_key(headers):
    response = TestClient(app).post(URL, json=PAYLOAD, headers=headers)
    assert response.status_code == 401


@pytest.mark.usefixtures("configured", "tools_must_not_run")
def test_rejects_tenant_not_bound_to_deployment():
    response = TestClient(app).post(
        URL, json={**PAYLOAD, "tenant_id": "22222222-2222-4222-8222-222222222222"},
        headers={"x-atlas-service-key": KEY})
    assert response.status_code == 403


@pytest.mark.usefixtures("tools_must_not_run")
@pytest.mark.parametrize("key,tenant", [
    ("", TENANT),
    ("short-key", TENANT),
    (KEY, ""),
], ids=["no-key", "short-key", "no-tenant"])
def test_misconfigured_deployment_is_unavailable_not_open(monkeypatch, key, tenant):
    monkeypatch.setenv("ATLAS_AGENT_SERVICE_KEY", key)
    monkeypatch.setenv("ATLAS_AGENT_TENANT_ID", tenant)
    response = TestClient(app).post(URL, json=PAYLOAD, headers={"x-atlas-service-key": key})
    assert response.status_code == 503


@pytest.mark.usefixtures("configured", "tools_must_not_run")
def test_rejects_unexpected_identity_fields():
    response = TestClient(app).post(
        URL, json={**PAYLOAD, "user_id": "admin", "scopes": ["*"]},
        headers={"x-atlas-service-key": KEY})
    assert response.status_code == 422
