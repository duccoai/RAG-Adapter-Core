import importlib
import pkgutil
import subprocess
import sys
from typing import Mapping

import pytest

from app.channels import registry
from app.channels.base import InboundMessage


def test_importing_channel_modules_does_not_load_settings_or_initialize_adapters():
    script = """
import importlib
import pkgutil
import sys
import app.channels

for module in pkgutil.walk_packages(
    app.channels.__path__,
    app.channels.__name__ + ".",
):
    importlib.import_module(module.name)

from app.channels.telegram import TelegramUpdate
from app.channels.zalo import ZaloAdapter

registry = importlib.import_module("app.channels.registry")
assert "app.core.config" not in sys.modules
assert registry._ADAPTERS == {}
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_initialize_adapters_registers_defaults(monkeypatch):
    monkeypatch.setattr(registry, "_ADAPTERS", {})

    registry.initialize_adapters()

    assert set(registry._ADAPTERS) == {"telegram", "zalo"}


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

        async def send_text(
            self,
            _recipient_id: str,
            _text: str,
            *,
            deadline: float | None = None,
        ) -> None:
            return None

    adapter = FakeAdapter()

    registry.register_adapter(adapter)

    assert registry.get_adapter("zalo") is adapter


def test_get_adapter_raises_for_unregistered_name(monkeypatch):
    monkeypatch.setattr(registry, "_ADAPTERS", {})

    with pytest.raises(KeyError, match="not registered"):
        registry.get_adapter("unknown")
