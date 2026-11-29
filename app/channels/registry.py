from app.channels.base import ChannelAdapter

_ADAPTERS: dict[str, ChannelAdapter] = {}


def register_adapter(adapter: ChannelAdapter) -> None:
    _ADAPTERS[adapter.name] = adapter


def get_adapter(name: str) -> ChannelAdapter:
    try:
        return _ADAPTERS[name]
    except KeyError:
        raise KeyError(f"Channel adapter '{name}' is not registered") from None


def initialize_adapters() -> None:
    from app.channels.telegram.adapter import TelegramAdapter
    from app.channels.zalo.adapter import ZaloAdapter

    if "zalo" not in _ADAPTERS:
        register_adapter(ZaloAdapter())
    if "telegram" not in _ADAPTERS:
        register_adapter(TelegramAdapter())
