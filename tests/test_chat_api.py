import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.v1 import chat as chat_api
from app.core.config import settings
from app.core.exceptions import AppBaseException, app_exception_handler
from app.domain import profile as profile_module
from app.domain import schema_factory
from app.domain.registry import clear_profile_cache
from app.services import chat_memory

CHAT_URL = "/api/v1/chat"
RESET_URL = f"{CHAT_URL}/memory/reset"
API_KEY = "test-chat-api-key"


def _create_client():
    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(chat_api.router, prefix="/api/v1")
    return TestClient(app)


@pytest.fixture
def client():
    return _create_client()


@pytest.fixture
def configure_chat_profile(monkeypatch):
    def configure(profile_name, profile_root):
        monkeypatch.setattr(settings, "DOMAIN_PROFILE", profile_name)
        monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(profile_root))
        clear_profile_cache()
        schema_factory.clear_model_caches()
        importlib.reload(chat_api)

    yield configure

    monkeypatch.undo()
    clear_profile_cache()
    schema_factory.clear_model_caches()
    importlib.reload(chat_api)


def test_medical_chat_response_keys_match_baseline(configure_chat_profile, monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    configure_chat_profile("medical", domain_root)
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    monkeypatch.setattr(
        chat_api,
        "answer_with_memory",
        AsyncMock(
            return_value=SimpleNamespace(
                answer="Answer",
                recommended_dosage="Dose",
                sources=["Source"],
                disclaimer="Disclaimer",
                urgency_flag=False,
            )
        ),
    )
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())

    with _create_client() as test_client:
        response = test_client.post(
            CHAT_URL,
            headers={"X-API-Key": API_KEY},
            json={"user_id": "user-1", "message": "question"},
        )

    assert response.status_code == 200
    assert set(response.json()) == {
        "reply",
        "sources",
        "disclaimer",
        "recommended_dosage",
        "urgency_flag",
        "is_mock",
    }


def test_chat_without_dosage_uses_profile_disclaimer(
    configure_chat_profile, monkeypatch, tmp_path
):
    profile_root = tmp_path / "domains"
    profile_dir = profile_root / "general"
    profile_dir.mkdir(parents=True)
    (profile_dir / "system.md").write_text("System prompt", encoding="utf-8")
    (profile_dir / "profile.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "general",
                "display_name": "General",
                "vector_table": "general_documents",
                "prompt_file": "system.md",
                "emergency": {
                    "keywords": [],
                    "message": "Emergency",
                    "source": "Emergency source",
                },
                "messages": {
                    "no_context": "No context",
                    "default_citation_source": "Source",
                    "retrieval_deadline_exceeded": "Deadline exceeded",
                    "retrieval_timeout": "Timed out",
                    "disclaimer": "Profile fallback",
                },
                "labels": {
                    "sources": "Sources:",
                    "context": "Context:",
                    "question": "Question:",
                    "history": "History:",
                },
                "answer_schema": {},
            }
        ),
        encoding="utf-8",
    )
    configure_chat_profile("general", profile_root)
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    monkeypatch.setattr(
        chat_api,
        "answer_with_memory",
        AsyncMock(
            return_value=SimpleNamespace(
                answer="Answer",
                sources=[],
                urgency_flag=False,
                disclaimer="Unexpected model disclaimer",
            )
        ),
    )
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())

    with _create_client() as test_client:
        response = test_client.post(
            CHAT_URL,
            headers={"X-API-Key": API_KEY},
            json={"user_id": "user-1", "message": "question"},
        )

    assert response.status_code == 200
    assert response.json()["disclaimer"] == "Profile fallback"
    assert "recommended_dosage" not in response.json()


def test_chat_response_exposes_server_notices(configure_chat_profile, monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    configure_chat_profile("medical", domain_root)
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    monkeypatch.setattr(
        chat_api,
        "answer_with_memory",
        AsyncMock(
            return_value=SimpleNamespace(
                answer="Answer",
                sources=[],
                notices=["Fixed notice"],
                urgency_flag=False,
            )
        ),
    )
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())

    with _create_client() as test_client:
        response = test_client.post(
            CHAT_URL,
            headers={"X-API-Key": API_KEY},
            json={"user_id": "user-1", "message": "question"},
        )

    assert response.status_code == 200
    assert response.json()["notices"] == ["Fixed notice"]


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
    assert response.json()["reply"] == "answer"
    assert "recommended_dosage" not in response.json()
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
        user_key=f"{profile_module.get_profile().name}:http:telegram:1",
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


def test_chat_domain_validation_and_context(configure_chat_profile, monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    configure_chat_profile("medical", domain_root)
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(API_KEY))
    answer = AsyncMock(
        return_value=SimpleNamespace(
            answer="answer",
            sources=[],
            disclaimer="",
            urgency_flag=False,
        )
    )
    monkeypatch.setattr(chat_api, "answer_with_memory", answer)
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())

    with _create_client() as test_client:
        # 1. Invalid domain returns 422
        res_invalid = test_client.post(
            CHAT_URL,
            headers={"X-API-Key": API_KEY},
            json={"user_id": "user-1", "message": "question", "domain": "nonexistent"},
        )
        assert res_invalid.status_code == 422

        # 2. Valid explicit domain uses domain_context
        res_valid = test_client.post(
            CHAT_URL,
            headers={"X-API-Key": API_KEY},
            json={"user_id": "user-1", "message": "question", "domain": "liturgy"},
        )
        assert res_valid.status_code == 200
        assert answer.await_args is not None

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
    redis.delete.assert_awaited_once_with(
        f"{settings.REDIS_KEY_PREFIX}:chat_ctx:v4:"
        f"{profile_module.get_profile().name}:http:telegram:1"
    )
    postgres_delete.assert_awaited_once_with(
        f"{profile_module.get_profile().name}:http:telegram:1"
    )
