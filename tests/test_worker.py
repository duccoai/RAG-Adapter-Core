import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.channels.base import InboundMessage
from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.db.chat_history_store import ChatHistoryPersistenceError
from app.schemas.medical import MedicalResponseSchema
from app.services import chat_memory, inbound_dispatcher
from app import worker
from app.worker import process_message, read_next_message


def _message() -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        sender_id="123",
        message_id="update-1",
        text="A valid health question",
        received_at=datetime.now(timezone.utc),
    )


def _stream_data(message: InboundMessage) -> str:
    return json.dumps(
        {
            "channel": message.channel,
            "sender_id": message.sender_id,
            "message_id": message.message_id,
            "text": message.text,
            "received_at": message.received_at.isoformat(),
        }
    )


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
        marker, stream, ttl, data, entry_id, attempts, error_type, error = args
        self.values[marker] = "1"
        self.dead_letters.append(
            {
                "stream": stream,
                "data": data,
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


def _patch_adapter(monkeypatch, adapter):
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)


def test_temporary_failure_stays_pending_then_retries_successfully(monkeypatch):
    redis = FakeRedis()
    answer_result = MedicalResponseSchema(
        answer="A sufficiently long answer.",
        sources=[],
        disclaimer="",
    )
    answer = AsyncMock(side_effect=[RuntimeError("temporary RAG failure"), answer_result])
    append = AsyncMock()
    save_turn = AsyncMock()
    send = AsyncMock()
    adapter = SimpleNamespace(max_message_chars=4000, send_text=send)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "save_chat_turn", save_turn)
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)
    fields = {"data": _stream_data(_message())}

    async def scenario():
        first = await process_message(redis, "1-0", fields)
        second = await process_message(redis, "1-0", fields)
        return first, second

    first, second = asyncio.run(scenario())

    assert (first, second) == (False, True)
    assert answer.await_count == 2
    append.assert_awaited_once()
    send.assert_awaited_once()
    assert redis.dead_letters == []
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_worker_accepts_pending_entries_with_legacy_payload_field(monkeypatch):
    redis = FakeRedis()
    message = _message()
    prepare = AsyncMock(return_value=(None, ["legacy reply"]))
    send = AsyncMock()
    adapter = SimpleNamespace(max_message_chars=4000, send_text=send)
    monkeypatch.setattr(worker, "prepare_inbound", prepare)
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        process_message(redis, "1-0", {"payload": _stream_data(message)})
    )

    assert processed is True
    send.assert_awaited_once()
    assert send.await_args.args == ("123", "legacy reply")
    assert send.await_args.kwargs["deadline"] is not None
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_retry_limit_moves_message_to_dead_letter_and_acks(monkeypatch):
    redis = FakeRedis()
    answer = AsyncMock(side_effect=RuntimeError("temporary RAG failure"))
    notify = AsyncMock()
    adapter = SimpleNamespace(max_message_chars=4000, send_text=AsyncMock())
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(worker, "_notify_dead_letter", notify)
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)
    fields = {"data": _stream_data(_message())}

    async def scenario():
        return [
            await process_message(redis, "1-0", fields)
            for _ in range(settings.INBOUND_QUEUE_MAX_ATTEMPTS)
        ]

    outcomes = asyncio.run(scenario())

    assert outcomes == [False, False, True]
    assert len(redis.dead_letters) == 1
    assert redis.dead_letters[0]["stream"] == "test:stream:dead"
    assert redis.dead_letters[0]["attempts"] == settings.INBOUND_QUEUE_MAX_ATTEMPTS
    notify.assert_awaited_once()
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_retry_resumes_from_saved_chunk_without_regenerating_answer(monkeypatch):
    redis = FakeRedis()
    answer = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="abcdefghijABCDEFGHIJ",
            sources=[],
            disclaimer="",
        )
    )
    append = AsyncMock()
    attempted_chunks = []
    delivered_chunks = []
    fail_second_chunk_once = True

    async def send_text(_recipient, text, *, deadline=None):
        nonlocal fail_second_chunk_once
        attempted_chunks.append(text)
        if text == "ABCDEFGHIJ" and fail_second_chunk_once:
            fail_second_chunk_once = False
            raise ConnectionError("temporary send failure")
        delivered_chunks.append(text)

    adapter = SimpleNamespace(max_message_chars=10, send_text=send_text)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "save_chat_turn", AsyncMock())
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)
    fields = {"data": _stream_data(_message())}

    async def scenario():
        first = await process_message(redis, "1-0", fields)
        second = await process_message(redis, "1-0", fields)
        return first, second

    first, second = asyncio.run(scenario())

    assert (first, second) == (False, True)
    answer.assert_awaited_once()
    append.assert_awaited_once()
    assert attempted_chunks[:3] == ["abcdefghij", "ABCDEFGHIJ", "ABCDEFGHIJ"]
    assert delivered_chunks[:2] == ["abcdefghij", "ABCDEFGHIJ"]
    assert attempted_chunks[3:] == delivered_chunks[2:]
    assert attempted_chunks[3:]
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_non_retryable_send_timeout_dead_letters_with_last_confirmed_checkpoint(
    monkeypatch,
):
    redis = FakeRedis()
    answer = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="abcdefghijABCDEFGHIJ",
            sources=[],
            disclaimer="",
        )
    )
    send = AsyncMock(
        side_effect=[
            None,
            AppBaseException(
                "send status unknown",
                status_code=503,
                retryable=False,
            ),
        ]
    )
    adapter = SimpleNamespace(max_message_chars=10, send_text=send)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(worker, "append_turn_once", AsyncMock())
    monkeypatch.setattr(worker, "save_chat_turn", AsyncMock())
    monkeypatch.setattr(worker, "_notify_dead_letter", AsyncMock())
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)

    processed = asyncio.run(
        process_message(
            redis,
            "1-0",
            {"data": _stream_data(_message())},
        )
    )

    assert processed is True
    assert send.await_count == 2
    saved_states = [
        json.loads(value)
        for key, value in redis.values.items()
        if ":inbound:state:" in key
    ]
    assert saved_states[0]["sent_chunks"] == 1
    assert len(redis.dead_letters) == 1
    assert redis.dead_letters[0]["error_type"] == "AppBaseException"
    redis.xack.assert_awaited_once_with("test:stream", "test:workers", "1-0")


def test_database_retry_does_not_resend_answer_to_user(monkeypatch, caplog):
    redis = FakeRedis()
    answer = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="A sufficiently long answer.",
            sources=[],
            disclaimer="",
        )
    )
    save_turn = AsyncMock(
        side_effect=[
            ChatHistoryPersistenceError(
                "telegram:123",
                "update-1",
                "08006",
            ),
            None,
        ]
    )
    append = AsyncMock()
    send = AsyncMock()
    adapter = SimpleNamespace(max_message_chars=4000, send_text=send)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)
    monkeypatch.setattr(worker, "append_turn_once", append)
    monkeypatch.setattr(worker, "save_chat_turn", save_turn)
    _patch_adapter(monkeypatch, adapter)
    _patch_stream_names(monkeypatch)
    message = _message()
    fields = {"data": _stream_data(message)}

    async def scenario():
        first = await process_message(redis, "1-0", fields)
        second = await process_message(redis, "1-0", fields)
        return first, second

    with caplog.at_level(logging.ERROR):
        first, second = asyncio.run(scenario())

    assert (first, second) == (False, True)
    answer.assert_awaited_once()
    send.assert_awaited_once()
    assert "A valid health question" not in caplog.text
    assert "A sufficiently long answer." not in caplog.text
    assert "telegram:123" in caplog.text
    assert message.message_id in caplog.text
    assert save_turn.await_count == 2
    save_turn.assert_awaited_with(
        user_key=chat_memory._key("telegram:123"),
        request_id=message.message_id,
        question="A valid health question",
        answer="A sufficiently long answer.",
    )


def test_worker_reclaims_pending_message_with_xautoclaim(monkeypatch):
    pending = ("1-0", {"data": "pending"})
    redis = SimpleNamespace(
        xautoclaim=AsyncMock(return_value=("0-0", [pending], [])),
        xreadgroup=AsyncMock(),
    )
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")

    result = asyncio.run(read_next_message(redis, "consumer-1"))

    assert result == pending
    redis.xautoclaim.assert_awaited_once()
    redis.xreadgroup.assert_not_awaited()
