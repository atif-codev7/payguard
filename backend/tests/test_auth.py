import uuid
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from app.config import settings
from app.models.idempotency import IdempotencyRecord, IdempotencyStatus


@pytest.mark.asyncio
async def test_api_routes_require_valid_api_key(unauth_client: AsyncClient):
    # Health probe remains accessible without API auth for load balancers
    health = await unauth_client.get("/health")
    assert health.status_code == 200

    protected_requests = [
        ("GET", "/api/v1/accounts", None),
        ("POST", "/api/v1/accounts", {"holder_name": "Unauthorized"}),
        ("POST", "/api/v1/transfers", {
            "source_account_id": "a",
            "destination_account_id": "b",
            "amount_cents": 100,
        }),
        ("GET", "/api/v1/ledger/audit", None),
        ("POST", "/api/v1/stress-test/reset", None),
    ]

    for method, path, body in protected_requests:
        missing_res = await unauth_client.request(method, path, json=body)
        assert missing_res.status_code == 401, f"{method} {path} should require API key"

        wrong_res = await unauth_client.request(
            method, path, json=body, headers={"X-API-Key": "wrong-key"}
        )
        assert wrong_res.status_code == 401, f"{method} {path} should reject wrong key"


@pytest.mark.asyncio
async def test_bearer_token_authentication_accepted(unauth_client: AsyncClient):
    res = await unauth_client.get(
        "/api/v1/accounts",
        headers={"Authorization": f"Bearer {settings.API_KEY}"},
    )
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_idempotency_record_persisted_atomically_with_transfer(client: AsyncClient, db_session):
    acc_a = (await client.post("/api/v1/accounts", json={
        "holder_name": "Atomic Sender",
        "account_type": "USER_CHECKING",
        "currency": "USD",
        "initial_deposit_cents": 5000,
    })).json()
    acc_b = (await client.post("/api/v1/accounts", json={
        "holder_name": "Atomic Receiver",
        "account_type": "USER_SAVINGS",
        "currency": "USD",
        "initial_deposit_cents": 0,
    })).json()

    key = f"atomic-idemp-{uuid.uuid4().hex}"
    res = await client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": acc_a["id"],
            "destination_account_id": acc_b["id"],
            "amount_cents": 1500,
            "description": "Atomic commit check",
        },
        headers={"Idempotency-Key": key},
    )
    assert res.status_code == 201
    txn_id = res.json()["transaction_id"]

    record = (
        await db_session.execute(select(IdempotencyRecord).where(IdempotencyRecord.key == key))
    ).scalars().first()
    assert record is not None
    assert record.status == IdempotencyStatus.COMPLETED.value
    assert record.response_code == 201
    assert txn_id in (record.response_body or "")
