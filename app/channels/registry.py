from app.channels.base import ChannelAdapter
from app.channels.telegram.adapter import TelegramAdapter
from app.channels.zalo import ZaloAdapter

_ADAPTERS: dict[str, ChannelAdapter] = {}


def register_adapter(adapter: ChannelAdapter) -> None:
    _ADAPTERS[adapter.name] = adapter


def get_adapter(name: str) -> ChannelAdapter:
    try:
        return _ADAPTERS[name]
    except KeyError:
        raise KeyError(f"Channel adapter '{name}' is not registered") from None


register_adapter(ZaloAdapter())
register_adapter(TelegramAdapter())
