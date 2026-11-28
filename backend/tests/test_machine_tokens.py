from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import settings
from app.main import app
from app.models.integrations import IntegrationToken, IntegrationTokenAudit

pytestmark = pytest.mark.asyncio


async def issue(crm, scopes, expires_days=30):
    response = await crm["http"].post(crm["base"] + "/integration-tokens", json={
        "name": "Машинный токен", "pipeline_id": str(crm["pipelines"][0].id),
        "expires_days": expires_days, "scopes": scopes})
    assert response.status_code == 201, response.text
    return response.json()


def machine_client(token=None, headers=None):
    base_headers = {"X-StudioFlow-Request": "1"}
    if token:
        base_headers["Authorization"] = "Bearer " + token
    if headers:
        base_headers.update(headers)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=base_headers)


async def audit_rows(crm):
    return (await crm["db"].scalars(select(IntegrationTokenAudit))).all()


async def test_read_token_scoped_to_own_workspace(crm):
    http, base = crm["http"], crm["base"]
    token = await issue(crm, ["crm:read"])
    assert token["scopes"] == ["crm:read"] and token["token"].startswith("sf_tok_")
    async with machine_client(token["token"]) as machine:
        # A deal exists in the foreign workspace and must stay invisible.
        from app.models import Deal as DealModel
        foreign_deal = DealModel(workspace_id=crm["spaces"][1].id, title="Чужая сделка",
            client_id=crm["clients"][1].id, pipeline_id=crm["pipelines"][1].id, stage_id=crm["stages"][1].id)
        crm["db"].add(foreign_deal)
        await crm["db"].commit()
        deals = await machine.get("/api/v1/machine/deals")
        assert deals.status_code == 200, deals.text
        assert [row["id"] for row in deals.json()] == []
        clients = await machine.get("/api/v1/machine/clients?search=Client 0")
        assert clients.status_code == 200 and len(clients.json()) == 1
        assert clients.json()[0]["name"] == "Client 0"
        contacts = await machine.get("/api/v1/machine/contacts")
        assert contacts.status_code == 200
        summary = await machine.get("/api/v1/machine/summary")
        assert summary.status_code == 200 and summary.json()["clients"] == 1
        # Foreign workspace objects are invisible even by their real ids.
        foreign = await machine.get("/api/v1/machine/deals/" + str(foreign_deal.id))
        assert foreign.status_code == 404
    stored = await crm["db"].get(IntegrationToken, __import__("uuid").UUID(token["id"]))
    assert stored.last_used_at is not None
    used = [row for row in await audit_rows(crm) if row.action == "USED"]
    assert len(used) >= 4 and all(row.token_id == stored.id for row in used)


async def test_wrong_scope_is_rejected_and_audited(crm):
    token = await issue(crm, ["leads:create"])
    async with machine_client(token["token"]) as machine:
        response = await machine.get("/api/v1/machine/deals")
        assert response.status_code == 401
    failed = [row for row in await audit_rows(crm) if row.action == "AUTH_FAILED"]
    assert len(failed) == 1 and failed[0].detail["reason"] == "scope"
    # The lead scope still works for incoming leads.
    async with machine_client(token["token"]) as machine:
        lead = await machine.post("/api/v1/integrations/leads", json={
            "request_key": str(uuid4()), "title": "Лид", "company_name": "ООО Тест"})
        assert lead.status_code == 201, lead.text


async def test_revoked_and_expired_tokens_are_rejected_with_audit(crm):
    token = await issue(crm, ["crm:read"])
    revoke = await crm["http"].post(crm["base"] + f'/integration-tokens/{token["id"]}/revoke')
    assert revoke.status_code == 200
    async with machine_client(token["token"]) as machine:
        assert (await machine.get("/api/v1/machine/deals")).status_code == 401
    expired = await issue(crm, ["crm:read"], expires_days=1)
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    await crm["db"].execute(update(IntegrationToken).where(IntegrationToken.id == __import__("uuid").UUID(expired["id"]))
                            .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
    await crm["db"].commit()
    async with machine_client(expired["token"]) as machine:
        assert (await machine.get("/api/v1/machine/deals")).status_code == 401
    failed = [row for row in await audit_rows(crm) if row.action == "AUTH_FAILED"]
    assert {row.detail["reason"] for row in failed} == {"revoked", "expired"}
    revoked_events = [row for row in await audit_rows(crm) if row.action == "REVOKED"]
    assert len(revoked_events) == 1


async def test_unknown_or_malformed_tokens_are_rejected(crm):
    for secret in (None, "sf_tok_", "garbage", "sf_lead_" + "x" * 200, "sf_tok_" + "unknown-value"):
        async with machine_client(secret) as machine:
            response = await machine.get("/api/v1/machine/deals")
            assert response.status_code == 401, secret


async def test_cookie_session_cannot_read_machine_api(crm):
    http = crm["http"]
    assert (await http.get("/api/v1/machine/deals")).status_code == 401
    # The browser session still manages tokens through the admin API.
    assert (await http.get(crm["base"] + "/integration-tokens")).status_code == 200


async def test_machine_auth_failures_are_rate_limited(crm, monkeypatch):
    monkeypatch.setattr(settings, "machine_auth_fail_limit", 3)
    for _ in range(3):
        async with machine_client("sf_tok_" + "nope") as machine:
            assert (await machine.get("/api/v1/machine/deals")).status_code == 401
    async with machine_client("sf_tok_" + "nope") as machine:
        response = await machine.get("/api/v1/machine/deals")
        assert response.status_code == 429 and response.headers.get("Retry-After") == "900"


async def test_machine_read_rate_limit_per_token(crm, monkeypatch):
    monkeypatch.setattr(settings, "machine_read_hour_limit", 2)
    token = await issue(crm, ["crm:read"])
    for _ in range(2):
        async with machine_client(token["token"]) as machine:
            assert (await machine.get("/api/v1/machine/deals")).status_code == 200
    async with machine_client(token["token"]) as machine:
        response = await machine.get("/api/v1/machine/deals")
        assert response.status_code == 429 and response.headers.get("Retry-After") == "3600"


async def test_token_scopes_are_persisted_and_listed(crm):
    token = await issue(crm, ["crm:read"])
    assert token["scopes"] == ["crm:read"]
    listed = (await crm["http"].get(crm["base"] + "/integration-tokens")).json()
    assert listed[0]["scopes"] == ["crm:read"]
    # Exactly one scope per token: quotas, prefixes and revocation stay independent.
    for bad in (["crm:read", "crm:read"], ["crm:read", "leads:create"], []):
        response = await crm["http"].post(crm["base"] + "/integration-tokens", json={
            "name": "Проверка", "pipeline_id": str(crm["pipelines"][0].id), "scopes": bad})
        assert response.status_code == 422, bad
    response = await crm["http"].post(crm["base"] + "/integration-tokens", json={
        "name": "Пусто", "pipeline_id": str(crm["pipelines"][0].id), "scopes": []})
    assert response.status_code == 422
