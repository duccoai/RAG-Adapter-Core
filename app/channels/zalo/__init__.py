from app.channels.base import InboundMessage

__all__ = ["InboundMessage", "ZaloAdapter"]


def __getattr__(name: str):
    if name == "ZaloAdapter":
        from app.channels.zalo.adapter import ZaloAdapter

        return ZaloAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
