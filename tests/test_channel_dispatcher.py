import asyncio
from datetime import datetime, timezone
from typing import Mapping
from unittest.mock import AsyncMock

import pytest

from app.channels.base import InboundMessage
from app.channels.messages import HINT_TEXT
from app.schemas.medical import MedicalResponseSchema
from app.services import inbound_dispatcher


class MockAdapter:
    name = "mock"
    dedup_ttl_seconds = 60
    max_message_chars = 1000

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def verify_request(self, _raw_body: bytes, _headers: Mapping[str, str]) -> bool:
        return True

    def parse_update(self, _raw_body: bytes) -> InboundMessage | None:
        return None

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        deadline: float | None = None,
    ) -> None:
        self.sent.append((recipient_id, text))


def _message(text: str, message_id: str = "message-1") -> InboundMessage:
    return InboundMessage(
        channel="mock",
        sender_id="mock-user",
        message_id=message_id,
        text=text,
        received_at=datetime.now(timezone.utc),
    )


def _use_adapter(monkeypatch, adapter: MockAdapter) -> None:
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)


def test_handler_does_not_claim_message_again(monkeypatch):
    adapter = MockAdapter()
    claim = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "claim_inbound", claim)
    _use_adapter(monkeypatch, adapter)
    monkeypatch.setattr(
        inbound_dispatcher,
        "answer_with_memory",
        AsyncMock(side_effect=RuntimeError("LLM unavailable")),
    )

    with pytest.raises(RuntimeError, match="LLM unavailable"):
        asyncio.run(inbound_dispatcher.handle_inbound(_message("câu hỏi hợp lệ")))

    claim.assert_not_awaited()


@pytest.mark.parametrize("text", ["a", "x" * 1001])
def test_invalid_message_length_sends_hint(monkeypatch, text):
    adapter = MockAdapter()
    answer = AsyncMock()
    _use_adapter(monkeypatch, adapter)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)

    asyncio.run(inbound_dispatcher.handle_inbound(_message(text)))

    answer.assert_not_awaited()
    assert adapter.sent == [("mock-user", HINT_TEXT)]


def test_rag_failure_propagates(monkeypatch):
    adapter = MockAdapter()
    _use_adapter(monkeypatch, adapter)
    monkeypatch.setattr(
        inbound_dispatcher,
        "answer_with_memory",
        AsyncMock(side_effect=RuntimeError("RAG unavailable")),
    )

    with pytest.raises(RuntimeError, match="RAG unavailable"):
        asyncio.run(inbound_dispatcher.handle_inbound(_message("câu hỏi hợp lệ")))

    assert adapter.sent == []


def test_send_failure_propagates(monkeypatch):
    adapter = MockAdapter()
    _use_adapter(monkeypatch, adapter)
    adapter.send_text = AsyncMock(side_effect=ConnectionError("channel unavailable"))
    monkeypatch.setattr(
        inbound_dispatcher,
        "answer_with_memory",
        AsyncMock(
            return_value=MedicalResponseSchema(
                answer="valid answer",
                sources=[],
                disclaimer="",
            )
        ),
    )

    with pytest.raises(ConnectionError, match="channel unavailable"):
        asyncio.run(inbound_dispatcher.handle_inbound(_message("câu hỏi hợp lệ")))
