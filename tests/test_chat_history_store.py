import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.db import chat_history_store


class DatabaseError(Exception):
    sqlstate = "08006"


def test_save_chat_turn_retries_without_logging_message_content(monkeypatch, caplog):
    connection = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                DatabaseError("private question/private answer"),
                "INSERT 0 1",
            ]
        )
    )

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )
    sleep = AsyncMock()
    monkeypatch.setattr(chat_history_store.asyncio, "sleep", sleep)

    with caplog.at_level(logging.WARNING):
        asyncio.run(
            chat_history_store.save_chat_turn(
                user_key="telegram:123",
                request_id="update-1",
                question="private question",
                answer="private answer",
            )
        )

    assert connection.execute.await_count == 2
    sql, *parameters = connection.execute.await_args.args
    assert "ON CONFLICT (user_key, request_id) DO NOTHING" in sql
    assert parameters == [
        "telegram:123",
        "update-1",
        "private question",
        "private answer",
    ]
    assert "08006" in caplog.text
    assert "private question" not in caplog.text
    assert "private answer" not in caplog.text
    sleep.assert_awaited_once()
