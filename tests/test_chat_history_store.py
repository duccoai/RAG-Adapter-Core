import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.config import settings
from app.db import chat_history_store


class DatabaseError(Exception):
    sqlstate = "08006"


class IdempotentInsertConnection:
    def __init__(self):
        self.rows = {}

    async def execute(self, sql, user_key, request_id, question, answer):
        assert "ON CONFLICT (user_key, request_id) DO NOTHING" in sql
        key = (user_key, request_id)
        if key in self.rows:
            return "INSERT 0 0"
        self.rows[key] = (question, answer)
        return "INSERT 0 1"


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
    assert "telegram:123" in caplog.text
    assert "update-1" in caplog.text
    assert "private question" not in caplog.text
    assert "private answer" not in caplog.text
    sleep.assert_awaited_once()


def test_duplicate_user_request_id_does_not_create_another_turn(monkeypatch):
    connection = IdempotentInsertConnection()

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    async def scenario():
        await chat_history_store.save_chat_turn(
            "http:user-1", "request-1", "question", "answer"
        )
        await chat_history_store.save_chat_turn(
            "http:user-1", "request-1", "question", "answer"
        )

    asyncio.run(scenario())

    assert connection.rows == {
        ("http:user-1", "request-1"): ("question", "answer")
    }


def test_load_recent_chat_turns_limits_window_and_returns_ordered_rows(monkeypatch):
    rows = [
        {"user_message": "old question", "assistant_message": "old answer"},
        {"user_message": "new question", "assistant_message": "new answer"},
    ]
    connection = SimpleNamespace(fetch=AsyncMock(return_value=rows))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    result = asyncio.run(
        chat_history_store.load_recent_chat_turns(
            "test-user",
            limit=5,
            within_seconds=86400,
        )
    )

    sql, *parameters = connection.fetch.await_args.args
    assert "created_at >= NOW() - ($2::double precision * INTERVAL '1 second')" in sql
    assert "ORDER BY created_at DESC, id DESC" in sql
    assert "LIMIT $3" in sql
    assert "ORDER BY created_at ASC, id ASC" in sql
    assert parameters == ["test-user", 86400.0, 5]
    assert result == [("old question", "old answer"), ("new question", "new answer")]


def test_load_context_window_scopes_domain_and_returns_recent_rows_oldest_first(
    monkeypatch,
):
    oldest = datetime(2026, 12, 16, 9, 40, tzinfo=timezone.utc)
    newest = datetime(2026, 12, 16, 9, 50, tzinfo=timezone.utc)
    rows = [
        {
            "user_message": "new question",
            "assistant_message": "new answer",
            "created_at": newest,
        },
        {
            "user_message": "old question",
            "assistant_message": "old answer",
            "created_at": oldest,
        },
    ]
    connection = SimpleNamespace(fetch=AsyncMock(return_value=rows))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)

    result = asyncio.run(
        chat_history_store.load_context_window(
            channel="telegram",
            chat_id="chat-1",
            domain="medical",
            now=now,
        )
    )

    sql, *parameters = connection.fetch.await_args.args
    assert "created_at >= $2::timestamptz" in sql
    assert "ORDER BY created_at DESC, id DESC" in sql
    assert "LIMIT $4" in sql
    assert parameters == [
        "medical:telegram:chat-1",
        now,
        float(settings.CONTEXT_WINDOW_MINUTES * 60),
        settings.CONTEXT_MAX_TURNS,
    ]
    assert result == [
        ("old question", "old answer", oldest),
        ("new question", "new answer", newest),
    ]


def test_load_context_window_uses_fixed_now_for_29_and_31_minute_boundary(
    monkeypatch,
):
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(settings, "CONTEXT_WINDOW_MINUTES", 30)
    rows = [
        {
            "user_message": "29-minute question",
            "assistant_message": "29-minute answer",
            "created_at": now - timedelta(minutes=29),
        },
        {
            "user_message": "31-minute question",
            "assistant_message": "31-minute answer",
            "created_at": now - timedelta(minutes=31),
        },
    ]

    async def fetch_rows(_sql, _user_key, query_now, window_seconds, limit):
        cutoff = query_now - timedelta(seconds=window_seconds)
        eligible = [row for row in rows if row["created_at"] >= cutoff]
        eligible.sort(key=lambda row: row["created_at"], reverse=True)
        return eligible[:limit]

    connection = SimpleNamespace(fetch=AsyncMock(side_effect=fetch_rows))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    result = asyncio.run(
        chat_history_store.load_context_window(
            channel="telegram",
            chat_id="chat-1",
            domain="medical",
            now=now,
        )
    )

    assert [turn[0] for turn in result] == ["29-minute question"]


def test_load_context_window_never_exceeds_context_max_turns(monkeypatch):
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    context_max_turns = settings.CONTEXT_MAX_TURNS
    rows = [
        {
            "user_message": f"question-{index}",
            "assistant_message": f"answer-{index}",
            "created_at": now - timedelta(minutes=index),
        }
        for index in range(context_max_turns + 3)
    ]

    async def fetch_rows(_sql, _user_key, query_now, window_seconds, limit):
        cutoff = query_now - timedelta(seconds=window_seconds)
        eligible = [row for row in rows if row["created_at"] >= cutoff]
        eligible.sort(key=lambda row: row["created_at"], reverse=True)
        return eligible[:limit]

    connection = SimpleNamespace(fetch=AsyncMock(side_effect=fetch_rows))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    result = asyncio.run(
        chat_history_store.load_context_window(
            channel="zalo",
            chat_id="user-1",
            domain="medical",
            now=now,
        )
    )

    assert len(result) <= context_max_turns
    assert len(result) == context_max_turns


def test_delete_chat_turns_scopes_delete_to_user(monkeypatch):
    connection = SimpleNamespace(execute=AsyncMock(return_value="DELETE 2"))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    asyncio.run(chat_history_store.delete_chat_turns("http:user-1"))

    sql, user_key = connection.execute.await_args.args
    assert sql == "DELETE FROM chat_turns WHERE user_key = $1"
    assert user_key == "http:user-1"


def test_delete_expired_chat_turns_uses_configured_retention_days(monkeypatch):
    connection = SimpleNamespace(execute=AsyncMock(return_value="DELETE 7"))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )

    deleted = asyncio.run(chat_history_store.delete_expired_chat_turns(30))

    sql, retention_days = connection.execute.await_args.args
    assert "created_at < NOW() - make_interval(days => $1)" in sql
    assert retention_days == 30
    assert deleted == 7
