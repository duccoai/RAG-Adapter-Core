import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.v1 import chat as chat_api
from app.channels.base import InboundMessage
from app.channels.registry import initialize_adapters
from app.core.config import settings
from app.core.exceptions import AppBaseException, app_exception_handler
from app.domain.profile import get_profile
from app.domain.registry import domain_context
from app.services import chat_memory_service, inbound_dispatcher, rag_engine


def _create_chat_client() -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(chat_api.router, prefix="/api/v1")
    return TestClient(app)


def test_medical_emergency_profile_has_no_invented_source():
    with domain_context("medical"):
        profile = get_profile()

    assert profile.emergency.source is None
    assert "Bộ Y tế" not in profile.emergency.message
    assert "Nguồn tham khảo" not in profile.emergency.message


def test_emergency_alert_uses_profile_only_and_skips_llm():
    with domain_context("medical"):
        expected_message = get_profile().emergency.message
        mock_generate = AsyncMock()
        mock_embed = AsyncMock()
        with (
            patch.object(rag_engine.client.aio.models, "generate_content", mock_generate),
            patch.object(rag_engine, "embed_queries", mock_embed),
        ):
            result = asyncio.run(rag_engine.answer_query("tôi bị đau ngực dữ dội"))

    assert result.urgency_flag is True
    assert result.sources == []
    assert result.answer == expected_message
    mock_generate.assert_not_awaited()
    mock_embed.assert_not_awaited()


def test_http_chat_emergency_has_no_source_label_and_skips_llm(monkeypatch):
    api_key = "test-emergency-api-key"
    monkeypatch.setattr(settings, "CHAT_API_KEY", SecretStr(api_key))
    monkeypatch.setattr(chat_api, "save_chat_turn", AsyncMock())
    mock_answer_query = AsyncMock()
    monkeypatch.setattr(chat_memory_service, "answer_query", mock_answer_query)

    mock_generate = AsyncMock()
    with domain_context("medical"):
        expected_message = get_profile().emergency.message

    with (
        patch.object(rag_engine.client.aio.models, "generate_content", mock_generate),
        _create_chat_client() as client,
    ):
        response = client.post(
            "/api/v1/chat",
            headers={"X-API-Key": api_key},
            json={
                "user_id": "emergency-user",
                "message": "tôi bị đau ngực dữ dội",
                "domain": "medical",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["urgency_flag"] is True
    assert body["sources"] == []
    assert body["reply"] == expected_message
    assert "Nguồn tham khảo" not in response.text
    assert "Bộ Y tế" not in response.text
    mock_answer_query.assert_not_awaited()
    mock_generate.assert_not_awaited()


@pytest.mark.parametrize("channel", ["telegram", "zalo"])
def test_channel_emergency_has_no_source_label_and_skips_llm(monkeypatch, channel):
    initialize_adapters()
    mock_answer_with_memory = AsyncMock()
    mock_generate = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", mock_answer_with_memory)

    with domain_context("medical"):
        expected_message = get_profile().emergency.message

    inbound = InboundMessage(
        channel=channel,
        sender_id="sender-1",
        message_id="msg-emergency-1",
        text="tôi bị đau ngực dữ dội",
        received_at=datetime.now(timezone.utc),
    )

    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result, chunks = asyncio.run(
            inbound_dispatcher.prepare_inbound(inbound, domain="medical")
        )

    rendered = "\n\n".join(chunks)
    assert result is None
    assert expected_message in rendered
    assert "Nguồn tham khảo" not in rendered
    assert "Bộ Y tế" not in rendered
    mock_answer_with_memory.assert_not_awaited()
    mock_generate.assert_not_awaited()
