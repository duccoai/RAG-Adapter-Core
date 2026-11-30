import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.v1 import telegram as telegram_api
from app.channels.registry import initialize_adapters
from app.channels.telegram.security import TELEGRAM_SECRET_HEADER
from app.core.config import settings
from app.core.exceptions import AppBaseException, app_exception_handler

WEBHOOK_SECRET = "telegram-webhook-secret"
WEBHOOK_URL = "/api/v1/telegram/webhook"


def _body(
    *,
    update_id: int = 1234,
    chat_type: str = "private",
    is_bot: bool = False,
    text: str = "How can I sleep better?",
) -> bytes:
    payload = {
        "update_id": update_id,
        "message": {
            "message_id": 42,
            "from": {"id": 91, "is_bot": is_bot, "first_name": "Test"},
            "chat": {"id": 5678, "type": chat_type},
            "date": 1_700_000_000,
            "text": text,
        },
    }
    return json.dumps(payload).encode("utf-8")


@pytest.fixture
def client(monkeypatch):
    initialize_adapters()
    monkeypatch.setattr(settings, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "TELEGRAM_WEBHOOK_SECRET",
        SecretStr(WEBHOOK_SECRET),
    )

    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(telegram_api.router, prefix="/api/v1")
    return TestClient(app)


def _post(
    client: TestClient,
    body: bytes,
    secret: str | None = WEBHOOK_SECRET,
):
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        headers[TELEGRAM_SECRET_HEADER] = secret
    return client.post(WEBHOOK_URL, content=body, headers=headers)


def test_webhook_returns_503_when_channel_is_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_ENABLED", False)

    response = _post(client, _body())

    assert response.status_code == 503


def test_webhook_returns_503_when_secret_is_not_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", None)

    response = _post(client, _body())

    assert response.status_code == 503


@pytest.mark.parametrize("secret", [None, "wrong-secret", ""])
def test_webhook_returns_403_for_missing_or_wrong_secret(client, secret):
    response = _post(client, _body(), secret=secret)

    assert response.status_code == 403
    assert response.json()["detail"] == "Secret token webhook không hợp lệ."


def test_webhook_returns_400_for_invalid_json(client):
    response = _post(client, b"{invalid-json")

    assert response.status_code == 400
    assert response.json()["detail"] == "Payload webhook không hợp lệ."


def test_webhook_returns_400_for_invalid_update_schema(client):
    response = _post(client, b'{"update_id":"not-an-integer"}')

    assert response.status_code == 400


def test_webhook_accepts_valid_update_and_queues_message(client, monkeypatch):
    claim = AsyncMock(return_value=True)
    monkeypatch.setattr(telegram_api, "claim_inbound", claim)

    response = _post(client, _body(update_id=9876))

    assert response.status_code == 200
    assert response.json() == {"success": True, "ignored": False}
    claim.assert_awaited_once()
    message = claim.await_args.args[0]
    assert message.channel == "telegram"
    assert message.sender_id == "5678"
    assert message.message_id == "9876"
    assert message.text == "How can I sleep better?"


def test_webhook_returns_503_when_queue_write_fails(client, monkeypatch):
    async def fail_enqueue(*_args):
        raise AppBaseException(
            "queue unavailable",
            status_code=503,
            retryable=True,
        )

    monkeypatch.setattr(telegram_api, "claim_inbound", fail_enqueue)

    response = _post(client, _body())

    assert response.status_code == 503
    assert response.json()["retryable"] is True


def test_webhook_ignores_duplicate_message(client, monkeypatch):
    claim = AsyncMock(return_value=False)
    monkeypatch.setattr(telegram_api, "claim_inbound", claim)

    response = _post(client, _body())

    assert response.status_code == 200
    assert response.json() == {"success": True, "ignored": True}
    claim.assert_awaited_once()


@pytest.mark.parametrize(
    ("chat_type", "is_bot"),
    [("group", False), ("private", True)],
    ids=["group-chat", "bot-sender"],
)
def test_webhook_ignores_group_chats_and_bots(
    client,
    monkeypatch,
    chat_type,
    is_bot,
):
    claim = AsyncMock()
    monkeypatch.setattr(telegram_api, "claim_inbound", claim)

    response = _post(
        client,
        _body(chat_type=chat_type, is_bot=is_bot),
    )

    assert response.status_code == 200
    assert response.json() == {"success": True, "ignored": True}
    claim.assert_not_awaited()
