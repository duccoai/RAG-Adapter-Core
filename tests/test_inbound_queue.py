import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.channels.base import InboundMessage
from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.schemas.medical import MedicalResponseSchema
from app.services import chat_memory_service, inbound_queue


def _message() -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        sender_id="123",
        message_id="update-1",
        text="A valid health question",
        received_at=datetime.now(timezone.utc),
    )


def _payload(message: InboundMessage) -> str:
    return json.dumps(
        {
            "channel": message.channel,
            "sender_id": message.sender_id,
            "message_id": message.message_id,
            "text": message.text,
            "received_at": message.received_at.isoformat(),
        }
    )


def test_inbound_payload_round_trips_datetime_and_message():
    message = _message()

    assert inbound_queue.deserialize_inbound(_payload(message)) == message


def test_enqueue_uses_bounded_stream_and_data_field(monkeypatch):
    redis = SimpleNamespace(eval=AsyncMock(return_value="1-0"))
    adapter = SimpleNamespace(name="telegram", dedup_ttl_seconds=60)
    monkeypatch.setattr(inbound_queue, "get_redis", lambda: redis)
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "test-prefix")
    monkeypatch.setattr(settings, "INBOUND_STREAM_MAXLEN", 500)

    enqueued = asyncio.run(inbound_queue.enqueue_if_new(_message(), adapter))

    assert enqueued is True
    script, key_count, dedup_key, stream_key, ttl, payload, max_len = (
        redis.eval.await_args.args
    )
    assert "MAXLEN" in script
    assert '"~"' in script
    assert '"data"' in script
    assert key_count == 2
    assert dedup_key == "test-prefix:channel:telegram:event:update-1"
    assert stream_key == "test-prefix:inbound:stream"
    assert ttl == 60
    assert '"message_id": "update-1"' in payload
    assert max_len == 500


def test_queue_failure_is_not_treated_as_success(monkeypatch):
    redis = SimpleNamespace(eval=AsyncMock(side_effect=ConnectionError("Redis down")))
    adapter = SimpleNamespace(name="telegram", dedup_ttl_seconds=60)
    monkeypatch.setattr(inbound_queue, "get_redis", lambda: redis)

    with pytest.raises(AppBaseException) as exc_info:
        asyncio.run(inbound_queue.enqueue_if_new(_message(), adapter))

    assert exc_info.value.status_code == 503
    assert exc_info.value.retryable is True
    script = inbound_queue._ENQUEUE_IF_NEW_SCRIPT
    assert '"NX"' in script
    assert "redis.pcall" in script
    assert 'redis.call("DEL", KEYS[1])' in script


def test_answer_can_defer_history_persistence(monkeypatch):
    append = AsyncMock()
    rag = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="A sufficiently long answer.",
            sources=[],
        )
    )
    monkeypatch.setattr(chat_memory_service, "append_turn", append)
    monkeypatch.setattr(chat_memory_service, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_memory_service, "_get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "answer_medical_query", rag)

    result = asyncio.run(
        chat_memory_service.answer_with_memory(
            user_id="telegram:123",
            message="A valid health question",
            persist_history=False,
        )
    )

    assert result.answer == "A sufficiently long answer."
    rag.assert_awaited_once()
    append.assert_not_awaited()
