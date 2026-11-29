from typing import Mapping

import pytest

from app.channels import registry
from app.channels.base import InboundMessage


def test_get_adapter_returns_registered_adapter(monkeypatch):
    adapters = {}
    monkeypatch.setattr(registry, "_ADAPTERS", adapters)

    class FakeAdapter:
        name = "zalo"
        max_message_chars = 2000
        dedup_ttl_seconds = 60

        def verify_request(self, _raw_body: bytes, _headers: Mapping[str, str]) -> bool:
            return True

        def parse_update(self, _raw_body: bytes) -> InboundMessage | None:
            return None

        async def send_text(self, _recipient_id: str, _text: str) -> None:
            return None

    adapter = FakeAdapter()

    registry.register_adapter(adapter)

    assert registry.get_adapter("zalo") is adapter


def test_get_adapter_raises_for_unregistered_name(monkeypatch):
    monkeypatch.setattr(registry, "_ADAPTERS", {})

    with pytest.raises(KeyError, match="not registered"):
        registry.get_adapter("unknown")
