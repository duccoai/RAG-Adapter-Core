import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.channels.base import InboundMessage
from app.core.exceptions import AppBaseException
from app.schemas.medical import MedicalResponseSchema
from app import worker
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


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.attempts = {}
        self.dead_letters = []
        self.xack = AsyncMock(return_value=1)

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return "OK"

    async def exists(self, key):
        return int(key in self.values)

    async def incr(self, key):
        self.attempts[key] = self.attempts.get(key, 0) + 1
        return self.attempts[key]

    async def expire(self, key, seconds):
        return True

    async def eval(self, script, numkeys, *args):
        marker, stream, ttl, payload, entry_id, attempts, error_type, error = args
        self.values[marker] = "1"
        self.dead_letters.append(
            {
                "stream": stream,
                "payload": payload,
                "source_entry_id": entry_id,
                "attempts": attempts,
                "error_type": error_type,
                "error": error,
            }
        )
        return 1


def _patch_stream_names(monkeypatch):
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")


def test_failed_processing_does_not_ack_message(monkeypatch):
    redis = FakeRedis()
    prepare = AsyncMock(side_effect=RuntimeError("LLM down"))
    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(_message())})
    )

    assert processed is False
    prepare.assert_awaited_once()
    redis.xack.assert_not_awaited()


def test_successful_processing_acks_message(monkeypatch):
    message = _message()
    redis = FakeRedis()
    answer = MedicalResponseSchema(answer="A sufficiently long answer.", sources=[])
    prepare = AsyncMock(return_value=(answer, ["answer"]))
    append = AsyncMock()

    async def send_chunks(_message, chunks, *, sent_chunks, on_chunk_sent):
        for index in range(sent_chunks, len(chunks)):
            await on_chunk_sent(index + 1)

    sent = AsyncMock(side_effect=send_chunks)
    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "send_inbound_chunks", sent)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )

    assert processed is True
    prepare.assert_awaited_once_with(message, persist_history=False)
    append.assert_awaited_once()
    sent.assert_awaited_once()
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_urgent_response_is_not_added_to_chat_history(monkeypatch):
    message = _message()
    redis = FakeRedis()
    prepare = AsyncMock(return_value=(None, ["urgent response"]))
    append = AsyncMock()

    async def send_chunks(_message, chunks, *, sent_chunks, on_chunk_sent):
        for index in range(sent_chunks, len(chunks)):
            await on_chunk_sent(index + 1)

    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "send_inbound_chunks", send_chunks)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )

    assert processed is True
    append.assert_not_awaited()


def test_retry_resumes_from_saved_chunk_without_regenerating_or_reappending(monkeypatch):
    message = _message()
    redis = FakeRedis()
    answer = MedicalResponseSchema(answer="A sufficiently long answer.", sources=[])
    prepare = AsyncMock(return_value=(answer, ["part 1", "part 2"]))
    append = AsyncMock()
    sent_parts = []
    failed_once = False

    async def send_chunks(_message, chunks, *, sent_chunks, on_chunk_sent):
        nonlocal failed_once
        for index in range(sent_chunks, len(chunks)):
            if index == 1 and not failed_once:
                failed_once = True
                raise ConnectionError("temporary send failure")
            sent_parts.append(chunks[index])
            await on_chunk_sent(index + 1)

    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "send_inbound_chunks", send_chunks)
    _patch_stream_names(monkeypatch)

    first = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )
    second = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )

    assert first is False
    assert second is True
    prepare.assert_awaited_once()
    append.assert_awaited_once()
    assert sent_parts == ["part 1", "part 2"]
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_non_retryable_failure_is_dead_lettered_and_acked(monkeypatch):
    redis = FakeRedis()
    prepare = AsyncMock(
        side_effect=AppBaseException("invalid operation", status_code=400)
    )
    notify = AsyncMock()
    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    monkeypatch.setattr(worker, "_notify_dead_letter", notify)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(_message())})
    )

    assert processed is True
    assert len(redis.dead_letters) == 1
    assert redis.dead_letters[0]["stream"] == "test:stream:dead"
    assert redis.dead_letters[0]["attempts"] == 1
    notify.assert_awaited_once()
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_retryable_failure_dead_letters_after_max_attempts(monkeypatch):
    redis = FakeRedis()
    prepare = AsyncMock(side_effect=RuntimeError("temporary dependency failure"))
    notify = AsyncMock()
    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    monkeypatch.setattr(worker, "_notify_dead_letter", notify)
    _patch_stream_names(monkeypatch)

    outcomes = [
        asyncio.run(
            worker.process_message(redis, "1-0", {"payload": _payload(_message())})
        )
        for _ in range(3)
    ]

    assert outcomes == [False, False, True]
    assert len(redis.dead_letters) == 1
    assert redis.dead_letters[0]["attempts"] == 3
    notify.assert_awaited_once()
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_worker_reclaims_pending_before_reading_new_messages(monkeypatch):
    pending = ("1-0", {"payload": "pending"})
    redis = SimpleNamespace(
        xautoclaim=AsyncMock(return_value=("0-0", [pending], [])),
        xreadgroup=AsyncMock(),
    )
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")

    result = asyncio.run(worker.read_next_message(redis, "consumer-1"))

    assert result == pending
    redis.xreadgroup.assert_not_awaited()
