import asyncio
from datetime import datetime, timezone
from typing import Mapping
from unittest.mock import AsyncMock

from app.channels.base import InboundMessage
from app.core.config import settings
from app.schemas.medical import MedicalResponseSchema
from app.services import inbound_dispatcher


class FakeAdapter:
    def __init__(self, name: str, dedup_ttl_seconds: int, max_message_chars: int = 1000):
        self.name = name
        self.dedup_ttl_seconds = dedup_ttl_seconds
        self.max_message_chars = max_message_chars
        self.sent: list[tuple[str, str]] = []

    def verify_request(self, _raw_body: bytes, _headers: Mapping[str, str]) -> bool:
        return True

    def parse_update(self, _raw_body: bytes) -> InboundMessage | None:
        return None

    async def send_text(self, recipient_id: str, text: str) -> None:
        self.sent.append((recipient_id, text))


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}
        self.calls: list[tuple[str, str, bool, int | None]] = []

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None):
        self.calls.append((key, value, nx, ex))
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True


def _message(
    channel: str = "zalo",
    sender_id: str = "zalo-user",
    message_id: str = "message-1",
    text: str | None = "xin chào",
) -> InboundMessage:
    return InboundMessage(
        channel=channel,
        sender_id=sender_id,
        message_id=message_id,
        text=text,
        received_at=datetime.now(timezone.utc),
    )


def test_claim_inbound_uses_adapter_ttl_and_channel_key(monkeypatch):
    redis = FakeRedis()
    adapter = FakeAdapter(name="telegram", dedup_ttl_seconds=123)
    monkeypatch.setattr(inbound_dispatcher, "get_redis", lambda: redis)
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "test-prefix")

    claimed = asyncio.run(inbound_dispatcher.claim_inbound(_message("telegram"), adapter))

    assert claimed is True
    assert redis.calls == [("test-prefix:telegram:event:message-1", "1", True, 123)]


def test_memory_user_id_preserves_zalo_and_namespaces_other_channels():
    assert inbound_dispatcher._memory_user_id(_message("zalo", "legacy-user")) == "legacy-user"
    assert inbound_dispatcher._memory_user_id(_message("telegram", "123")) == "telegram:123"


def test_handle_inbound_keeps_zalo_user_id_for_conversation_history(monkeypatch):
    adapter = FakeAdapter(name="zalo", dedup_ttl_seconds=60)
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)
    monkeypatch.setattr(inbound_dispatcher, "claim_inbound", AsyncMock(return_value=True))
    answer = AsyncMock(
        return_value=MedicalResponseSchema(
            answer="Đây là câu trả lời.",
            recommended_dosage=None,
            sources=[],
            disclaimer="",
            urgency_flag=False,
        )
    )
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", answer)

    asyncio.run(
        inbound_dispatcher.handle_inbound(
            _message(sender_id="legacy-zalo-user", text="câu hỏi hợp lệ")
        )
    )

    answer.assert_awaited_once_with(user_id="legacy-zalo-user", message="câu hỏi hợp lệ")
    assert adapter.sent == [("legacy-zalo-user", "Đây là câu trả lời.")]
