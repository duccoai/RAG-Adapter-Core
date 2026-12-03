from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.v1 import chat as chat_api
from app.core.config import settings
from app.core.exceptions import AppBaseException, app_exception_handler
from app.services import chat_memory

CHAT_URL = "/api/v1/chat"
RESET_URL = f"{CHAT_URL}/memory/reset"
API_KEY = "test-chat-api-key"


@pytest.fixture
def client():
    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(chat_api.router, prefix="/api/v1")
    return TestClient(app)


def test_chat_rejects_missing_api_key(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))

    response = client.post(
        CHAT_URL,
        json={"user_id": "telegram:1", "message": "question"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "API key không hợp lệ."


def test_chat_rejects_wrong_api_key(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))

    response = client.post(
        CHAT_URL,
        headers={"X-API-Key": "wrong-key"},
        json={"user_id": "telegram:1", "message": "question"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "API key không hợp lệ."


@pytest.mark.parametrize("endpoint", [CHAT_URL, RESET_URL])
def test_chat_endpoints_return_503_when_api_key_is_not_configured(
    client, monkeypatch, endpoint
):
    monkeypatch.setattr(settings, "CHAT_API_KEY", None)
    payload = (
        {"user_id": "telegram:1", "message": "question"}
        if endpoint == CHAT_URL
        else {"user_id": "telegram:1"}
    )

    response = client.post(endpoint, json=payload)

    assert response.status_code == 503
    assert response.json()["detail"] == "API chưa cấu hình khóa."


def test_chat_uses_http_namespaced_memory_key(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    answer = AsyncMock(
        return_value=SimpleNamespace(
            answer="answer",
            recommended_dosage=None,
            sources=[],
            disclaimer="",
            urgency_flag=False,
        )
    )
    monkeypatch.setattr(chat_api, "answer_with_memory", answer)
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())

    response = client.post(
        CHAT_URL,
        headers={"X-API-Key": API_KEY},
        json={"user_id": "telegram:1", "message": "question"},
    )

    assert response.status_code == 200
    assert response.json()["recommended_dosage"] is None
    assert answer.await_args.kwargs["user_id"] == "http:telegram:1"


def test_chat_persists_turn_with_generated_request_id(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    answer = AsyncMock(
        return_value=SimpleNamespace(
            answer="answer",
            recommended_dosage=None,
            sources=[],
            disclaimer="",
            urgency_flag=False,
        )
    )
    save_turn = AsyncMock()
    request_id = UUID("a1b2c3d4-e5f6-4789-8abc-def012345678")
    monkeypatch.setattr(chat_api, "answer_with_memory", answer)
    monkeypatch.setattr(chat_api, "save_chat_turn", save_turn)
    monkeypatch.setattr(chat_api, "uuid4", lambda: request_id)

    response = client.post(
        CHAT_URL,
        headers={"X-API-Key": API_KEY},
        json={"user_id": "telegram:1", "message": "question"},
    )

    assert response.status_code == 200
    save_turn.assert_awaited_once_with(
        user_key="http:telegram:1",
        request_id=str(request_id),
        question="question",
        answer="answer",
    )


def test_reset_only_clears_http_namespaced_memory_key(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    clear_history = AsyncMock()
    monkeypatch.setattr(chat_api, "clear_history", clear_history)

    response = client.post(
        RESET_URL,
        headers={"X-API-Key": API_KEY},
        json={"user_id": "telegram:1"},
    )

    assert response.status_code == 200
    clear_history.assert_awaited_once_with("http:telegram:1")


def test_reset_does_not_report_success_when_storage_delete_fails(client, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    redis = SimpleNamespace(delete=AsyncMock(return_value=1))
    postgres_delete = AsyncMock(
        side_effect=RuntimeError("database delete failed")
    )
    monkeypatch.setattr(
        chat_memory,
        "get_redis",
        lambda: redis,
    )
    monkeypatch.setattr(chat_memory, "delete_chat_turns", postgres_delete)

    response = TestClient(
        client.app,
        raise_server_exceptions=False,
    ).post(
        RESET_URL,
        headers={"X-API-Key": API_KEY},
        json={"user_id": "telegram:1"},
    )

    assert response.status_code == 500
    redis.delete.assert_awaited_once_with("medrag:memory:http:telegram:1")
    postgres_delete.assert_awaited_once_with("http:telegram:1")
