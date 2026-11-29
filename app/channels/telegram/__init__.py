__all__ = ["TelegramChat", "TelegramMessage", "TelegramUpdate", "TelegramUser"]


def __getattr__(name: str):
    if name in __all__:
        from app.channels.telegram import schemas

        return getattr(schemas, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
