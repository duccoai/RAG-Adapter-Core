import asyncio
import json
import time
from datetime import timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from app.channels.telegram import client as telegram_client
from app.channels.telegram.adapter import TelegramAdapter
from app.channels.telegram.security import TELEGRAM_SECRET_HEADER
from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException
from app.domain.schema_factory import get_disclaimer
from app.schemas.medical import MedicalResponseSchema
from app.services import inbound_dispatcher, inbound_queue

WEBHOOK_SECRET = "telegram-webhook-secret"
BOT_TOKEN = "telegram-bot-token"


def _update(
    *,
    update_id: int = 1234,
    chat_id: int = 5678,
    chat_type: str = "private",
    is_bot: bool = False,
    text: str | None = "How can I sleep better?",
) -> dict:
    message = {
        "message_id": 42,
        "from": {"id": 91, "is_bot": is_bot, "first_name": "Test"},
        "chat": {"id": chat_id, "type": chat_type},
        "date": 1_700_000_000,
    }
    if text is not None:
        message["text"] = text
    return {"update_id": update_id, "message": message}


def _raw(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")


@pytest.fixture
def adapter(monkeypatch) -> TelegramAdapter:
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", SecretStr(WEBHOOK_SECRET))
    monkeypatch.setattr(settings, "TELEGRAM_REPLY_MAX_CHARS", 4000)
    monkeypatch.setattr(settings, "TELEGRAM_EVENT_DEDUP_TTL_SECONDS", 3600)
    return TelegramAdapter()


def test_verify_request_accepts_secret_and_case_insensitive_header(adapter):
    assert adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER: WEBHOOK_SECRET},
    )
    assert adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER.lower(): WEBHOOK_SECRET},
    )


def test_verify_request_rejects_wrong_or_missing_secret(adapter, monkeypatch):
    assert not adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER: "wrong-secret"},
    )
    assert not adapter.verify_request(b"unused", {})
    assert not adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER: ""},
    )

    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", None)
    assert not adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER: WEBHOOK_SECRET},
    )

    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", SecretStr(""))
    assert not adapter.verify_request(
        b"unused",
        {TELEGRAM_SECRET_HEADER: WEBHOOK_SECRET},
    )


def test_parse_update_maps_private_text_and_update_id(adapter):
    message = adapter.parse_update(_raw(_update()))

    assert message is not None
    assert message.channel == "telegram"
    assert message.sender_id == "5678"
    assert message.message_id == "1234"
    assert message.text == "How can I sleep better?"
    assert message.received_at.tzinfo == timezone.utc


@pytest.mark.parametrize(
    ("chat_type", "is_bot"),
    [("group", False), ("private", True)],
    ids=["group-chat", "bot-sender"],
)
def test_parse_update_ignores_group_chats_and_bots(adapter, chat_type, is_bot):
    assert adapter.parse_update(
        _raw(_update(chat_type=chat_type, is_bot=is_bot))
    ) is None


def test_parse_update_keeps_sticker_as_non_text_message(adapter):
    payload = _update(text=None)
    payload["message"]["sticker"] = {"file_id": "sticker-file"}

    message = adapter.parse_update(_raw(payload))

    assert message is not None
    assert message.message_id == "1234"
    assert message.text is None


def test_parse_update_ignores_invalid_json(adapter):
    assert adapter.parse_update(b"{invalid-json") is None


def test_send_text_strips_markdown_emphasis(adapter, monkeypatch):
    send_message = AsyncMock()
    monkeypatch.setattr(telegram_client, "send_message", send_message)

    asyncio.run(adapter.send_text("5678", "**a**\n# Tiêu đề"))

    send_message.assert_awaited_once_with(
        "5678",
        "a\nTiêu đề",
        deadline=None,
    )


def test_inbound_dedup_uses_telegram_update_id(adapter, monkeypatch):
    message = adapter.parse_update(_raw(_update(update_id=8765)))
    assert message is not None

    redis = SimpleNamespace(eval=AsyncMock(side_effect=["8765-0", None]))
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "test-prefix")
    monkeypatch.setattr(settings, "INBOUND_STREAM_MAXLEN", 250)
    monkeypatch.setattr(inbound_queue, "get_redis", lambda: redis)

    first_claim = asyncio.run(inbound_dispatcher.claim_inbound(message, adapter))
    duplicate_claim = asyncio.run(inbound_dispatcher.claim_inbound(message, adapter))

    assert first_claim is True
    assert duplicate_claim is False
    assert redis.eval.await_count == 2
    script, key_count, dedup_key, stream_key, ttl, payload, max_len = (
        redis.eval.await_args_list[0].args
    )
    assert "XADD" in script
    assert '"MAXLEN", "~", ARGV[3], "*", "data", ARGV[2]' in script
    assert key_count == 2
    assert dedup_key == "test-prefix:channel:telegram:event:8765"
    assert stream_key == "test-prefix:inbound:stream"
    assert ttl == 3600
    assert '"message_id": "8765"' in payload
    assert max_len == 250


def test_dispatcher_uses_telegram_memory_namespace(adapter, monkeypatch):
    message = adapter.parse_update(_raw(_update(text="How can I sleep?")))
    assert message is not None

    answer = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="Keep a consistent bedtime and wake time.",
            disclaimer="",
        )
    )
    send_text = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(adapter, "send_text", send_text)

    asyncio.run(inbound_dispatcher.handle_inbound(message))

    answer.assert_awaited_once_with(
        user_id="telegram:5678",
        message="How can I sleep?",
        persist_history=True,
    )
    send_text.assert_awaited_once()


def test_dispatcher_splits_replies_at_telegram_limit(adapter, monkeypatch):
    message = adapter.parse_update(_raw(_update(text="Question long enough")))
    assert message is not None

    expected_answer = "A" * 4101
    answer = AsyncMock(
        return_value=MedicalResponseSchema(answer=expected_answer, disclaimer="")
    )
    send_text = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(adapter, "send_text", send_text)

    asyncio.run(inbound_dispatcher.handle_inbound(message))

    chunks = [call.args[1] for call in send_text.await_args_list]
    assert len(chunks) == 3
    assert all(len(chunk) <= 4000 for chunk in chunks)
    assert "".join(chunks[:2]) == expected_answer
    assert chunks[2] == get_disclaimer()


@pytest.fixture
def telegram_post(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", SecretStr(BOT_TOKEN))
    monkeypatch.setattr(settings, "TELEGRAM_API_BASE_URL", "https://api.telegram.org")
    post = AsyncMock()
    monkeypatch.setattr(
        telegram_client,
        "_get_http_client",
        lambda: SimpleNamespace(post=post),
    )
    return post


def _response(status_code: int, body: dict) -> httpx.Response:
    request = httpx.Request("POST", "https://api.telegram.org/sendMessage")
    return httpx.Response(status_code, json=body, request=request)


@pytest.mark.parametrize("status_code", [429, 500])
def test_send_message_classifies_429_and_500_as_transient(
    telegram_post,
    status_code,
    monkeypatch,
):
    telegram_post.return_value = _response(status_code, {"ok": False})
    monkeypatch.setattr(telegram_client.asyncio, "sleep", AsyncMock())

    with pytest.raises(TransientServiceException):
        asyncio.run(telegram_client.send_message("5678", "Hello"))

    assert telegram_post.await_count == (1 if status_code == 429 else 2)


def test_send_message_waits_exact_telegram_retry_after(telegram_post, monkeypatch):
    telegram_post.side_effect = [
        _response(429, {"ok": False, "parameters": {"retry_after": 2}}),
        _response(200, {"ok": True}),
    ]
    sleep = AsyncMock()
    monkeypatch.setattr(telegram_client.asyncio, "sleep", sleep)

    asyncio.run(telegram_client.send_message("5678", "Hello"))

    sleep.assert_awaited_once_with(2.0)
    assert telegram_post.await_count == 2


def test_send_message_skips_retry_after_that_exceeds_remaining_budget(
    telegram_post,
    monkeypatch,
):
    telegram_post.return_value = _response(
        429,
        {"ok": False, "parameters": {"retry_after": 1}},
    )
    sleep = AsyncMock()
    monkeypatch.setattr(telegram_client.asyncio, "sleep", sleep)

    with pytest.raises(TransientServiceException):
        asyncio.run(
            telegram_client.send_message(
                "5678",
                "Hello",
                deadline=time.monotonic() + settings.TELEGRAM_REQUEST_TIMEOUT + 0.5,
            )
        )

    telegram_post.assert_awaited_once()
    sleep.assert_not_awaited()


def test_send_message_retries_safe_server_error_with_backoff(
    telegram_post,
    monkeypatch,
):
    telegram_post.side_effect = [
        _response(503, {"ok": False}),
        _response(200, {"ok": True}),
    ]
    sleep = AsyncMock()
    monkeypatch.setattr(telegram_client.asyncio, "sleep", sleep)
    monkeypatch.setattr(telegram_client, "retry_delay", lambda _attempt: 0.25)

    asyncio.run(telegram_client.send_message("5678", "Hello"))

    sleep.assert_awaited_once_with(0.25)
    assert telegram_post.await_count == 2


def test_send_message_retries_preconnect_error(telegram_post, monkeypatch):
    telegram_post.side_effect = [
        httpx.ConnectError("connection refused"),
        _response(200, {"ok": True}),
    ]
    sleep = AsyncMock()
    monkeypatch.setattr(telegram_client.asyncio, "sleep", sleep)

    asyncio.run(telegram_client.send_message("5678", "Hello"))

    assert telegram_post.await_count == 2
    sleep.assert_awaited_once()


def test_send_message_does_not_retry_timeout(telegram_post):
    telegram_post.side_effect = httpx.ReadTimeout("response timed out")

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(telegram_client.send_message("5678", "Hello"))

    assert exc.value.retryable is False
    telegram_post.assert_awaited_once()


def test_send_message_posts_to_bot_api(telegram_post):
    telegram_post.return_value = _response(200, {"ok": True})

    asyncio.run(telegram_client.send_message("5678", "Hello"))

    args, kwargs = telegram_post.await_args
    assert args[0] == (
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    )
    assert kwargs["json"] == {
        "chat_id": "5678",
        "text": "Hello",
        "link_preview_options": {"is_disabled": True},
    }


def test_send_message_classifies_other_api_errors_as_business_errors(telegram_post):
    telegram_post.return_value = _response(
        400,
        {"ok": False, "description": "Bad Request"},
    )

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(telegram_client.send_message("5678", "Hello"))

    assert exc.value.status_code == 503
    assert exc.value.retryable is False
    telegram_post.assert_awaited_once()
