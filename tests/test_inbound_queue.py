import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.channels.base import InboundMessage
from app import worker
from app.services import inbound_queue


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

    with pytest.raises(ConnectionError, match="Redis down"):
        asyncio.run(inbound_queue.enqueue_if_new(_message(), adapter))


def test_failed_processing_does_not_ack_message(monkeypatch):
    message = _message()
    redis = SimpleNamespace(xack=AsyncMock())
    handle = AsyncMock(side_effect=RuntimeError("LLM down"))
    monkeypatch.setattr(worker, "handle_inbound", handle)
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )

    assert processed is False
    handle.assert_awaited_once_with(message)
    redis.xack.assert_not_awaited()


def test_successful_processing_acks_message(monkeypatch):
    message = _message()
    redis = SimpleNamespace(xack=AsyncMock(return_value=1))
    handle = AsyncMock()
    monkeypatch.setattr(worker, "handle_inbound", handle)
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")

    processed = asyncio.run(
        worker.process_message(redis, "1-0", {"payload": _payload(message)})
    )

    assert processed is True
    handle.assert_awaited_once_with(message)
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
