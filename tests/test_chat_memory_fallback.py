import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.db import chat_history_store
from app.services import chat_memory
from app.services import chat_memory_service


class FakeRedis:
    def __init__(self):
        self.items = []
        self.expiry = None
        self.deleted_key = None
        self.eval_calls = 0

    async def lrange(self, _key, _start, _end):
        return list(self.items)

    async def eval(self, _script, _numkeys, _key, expiry, *items):
        self.eval_calls += 1
        if not self.items:
            self.items.extend(items)
            self.expiry = int(expiry)
        return list(self.items)

    async def delete(self, key):
        self.deleted_key = key
        self.items.clear()
        return 1

    async def flushall(self):
        self.items.clear()


class KeyedFakeRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.items_by_key = {}

    async def lrange(self, key, _start, _end):
        return list(self.items_by_key.get(key, []))

    async def eval(self, _script, _numkeys, key, _expiry, *items):
        self.eval_calls += 1
        if key not in self.items_by_key:
            self.items_by_key[key] = list(items)
        return list(self.items_by_key[key])


def test_cache_miss_restores_recent_postgres_turns_in_order(monkeypatch, caplog):
    redis = FakeRedis()
    created_at = datetime.now(timezone.utc)
    turns = [(f"q{i}", f"a{i}", created_at) for i in range(1, 6)]
    load_context = AsyncMock(return_value=turns)
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", load_context)
    user_key = "test-user"

    async def scenario():
        history = await chat_memory.load_history(user_key)
        cached_history = await chat_memory.load_history(user_key)
        return history, cached_history

    with caplog.at_level(logging.INFO, logger=chat_memory.__name__):
        history, cached_history = asyncio.run(scenario())
    expected = [
        message
        for question, answer, timestamp in turns
        for message in (
            {"role": "user", "content": question, "created_at": timestamp.isoformat()},
            {"role": "assistant", "content": answer, "created_at": timestamp.isoformat()},
        )
    ]

    assert history == expected
    assert cached_history == expected
    assert [json.loads(item) for item in redis.items] == expected
    assert redis.expiry == settings.CONTEXT_WINDOW_MINUTES * 60
    assert "context: turns=5 " in caplog.text
    assert "source=db" in caplog.text
    assert "q1" not in caplog.text
    load_context.assert_awaited_once_with(
        channel="zalo",
        chat_id=user_key,
        domain=chat_memory.get_profile().name,
        now=load_context.await_args.kwargs["now"],
    )


def test_redis_history_filters_expired_turns_and_logs_only_context_metadata(
    monkeypatch,
    caplog,
):
    redis = FakeRedis()
    now = datetime.now(timezone.utc)
    expired = (
        now - timedelta(minutes=settings.CONTEXT_WINDOW_MINUTES, seconds=1)
    ).isoformat()
    current = now.isoformat()
    redis.items = [
        json.dumps({"role": "user", "content": "expired question", "created_at": expired}),
        json.dumps({"role": "assistant", "content": "expired answer", "created_at": expired}),
        json.dumps({"role": "user", "content": "private question", "created_at": current}),
        json.dumps({"role": "assistant", "content": "private answer", "created_at": current}),
    ]
    load_context = AsyncMock()
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", load_context)

    with caplog.at_level(logging.INFO, logger=chat_memory.__name__):
        history = asyncio.run(chat_memory.load_history("test-user"))

    assert [turn["content"] for turn in history] == [
        "private question",
        "private answer",
    ]
    assert "context: turns=1 window_min=" in caplog.text
    assert "source=redis" in caplog.text
    assert "private question" not in caplog.text
    load_context.assert_not_awaited()


def test_redis_history_never_exceeds_context_max_turns(monkeypatch):
    redis = FakeRedis()
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(settings, "CONTEXT_MAX_TURNS", 2)
    context_max_turns = settings.CONTEXT_MAX_TURNS
    redis.items = [
        json.dumps(
            {
                "role": role,
                "content": f"{role}-{index}",
                "created_at": now.isoformat(),
            }
        )
        for index in range(context_max_turns + 2)
        for role in ("user", "assistant")
    ]
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", AsyncMock())

    history = asyncio.run(chat_memory.load_history("test-user", now=now))

    assert len(history) == context_max_turns * 2
    assert history[0]["content"] == f"user-{context_max_turns}"
    assert history[-1]["content"] == (
        f"assistant-{context_max_turns + 1}"
    )


def test_stale_only_redis_key_uses_recent_database_context(monkeypatch):
    redis = FakeRedis()
    expired = (
        datetime.now(timezone.utc)
        - timedelta(minutes=settings.CONTEXT_WINDOW_MINUTES, seconds=1)
    ).isoformat()
    redis.items = [
        json.dumps(
            {"role": "user", "content": "expired question", "created_at": expired}
        ),
        json.dumps(
            {"role": "assistant", "content": "expired answer", "created_at": expired}
        ),
    ]
    created_at = datetime.now(timezone.utc)
    load_context = AsyncMock(
        return_value=[("fresh question", "fresh answer", created_at)]
    )
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", load_context)

    history = asyncio.run(chat_memory.load_history("test-user"))

    assert [turn["content"] for turn in history] == [
        "fresh question",
        "fresh answer",
    ]
    assert all(turn["created_at"] == created_at.isoformat() for turn in history)


def test_flushed_cache_drops_expired_followup_context_without_deleting_db_rows(
    monkeypatch,
):
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    redis = FakeRedis()
    recent_redis_timestamp = (now - timedelta(minutes=10)).isoformat()
    redis.items = [
        json.dumps(
            {
                "role": "user",
                "content": "Nhà thờ Đức Bà ở đâu?",
                "created_at": recent_redis_timestamp,
            }
        ),
        json.dumps(
            {
                "role": "assistant",
                "content": "Ở Quận 1.",
                "created_at": recent_redis_timestamp,
            }
        ),
    ]
    database_rows = [
        {
            "user_key": "liturgy:telegram:42",
            "user_message": "Nhà thờ Đức Bà ở đâu?",
            "assistant_message": "Ở Quận 1.",
            "created_at": now - timedelta(minutes=31),
        }
    ]

    async def fetch_rows(_sql, user_key, query_now, window_seconds, limit):
        cutoff = query_now - timedelta(seconds=window_seconds)
        eligible = [
            row
            for row in database_rows
            if row["user_key"] == user_key and row["created_at"] >= cutoff
        ]
        eligible.sort(key=lambda row: row["created_at"], reverse=True)
        return eligible[:limit]

    connection = SimpleNamespace(fetch=AsyncMock(side_effect=fetch_rows))

    @asynccontextmanager
    async def acquire():
        yield connection

    monkeypatch.setattr(settings, "CONTEXT_WINDOW_MINUTES", 30)
    monkeypatch.setattr(
        chat_memory,
        "get_profile",
        lambda: SimpleNamespace(name="liturgy"),
    )
    monkeypatch.setattr(
        chat_history_store,
        "get_db_pool",
        AsyncMock(return_value=SimpleNamespace(acquire=acquire)),
    )
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(
        chat_memory_service,
        "load_history",
        lambda user_id: chat_memory.load_history(user_id, now=now),
    )
    answer_query = AsyncMock(
        return_value=SimpleNamespace(
            urgency_flag=False,
            answer="Bạn đang hỏi nhà thờ nào?",
        )
    )
    monkeypatch.setattr(chat_memory_service, "answer_query", answer_query)
    monkeypatch.setattr(chat_memory_service, "_get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())
    count_before = len(database_rows)

    async def scenario():
        await redis.flushall()
        return await chat_memory_service.answer_with_memory(
            "telegram:42",
            "Nhà thờ đó có lễ lúc mấy giờ?",
        )

    result = asyncio.run(scenario())

    assert result.answer == "Bạn đang hỏi nhà thờ nào?"
    assert answer_query.await_args.kwargs["history"] == []
    assert answer_query.await_args.kwargs["query"] == "Nhà thờ đó có lễ lúc mấy giờ?"
    assert len(database_rows) == count_before == 1
    assert connection.fetch.await_args.args[1] == "liturgy:telegram:42"


def test_profiles_do_not_share_history_for_the_same_user(monkeypatch):
    redis = KeyedFakeRedis()
    active_profile = ["medical"]
    database_turns = {
        "medical:same-user": [
            ("medical question", "medical answer", datetime.now(timezone.utc))
        ],
        "liturgy:same-user": [
            ("liturgy question", "liturgy answer", datetime.now(timezone.utc))
        ],
    }
    queried_keys = []

    async def load_context(channel, chat_id, domain, now):
        assert channel == "zalo"
        assert isinstance(now, datetime)
        user_key = f"{domain}:{chat_id}"
        queried_keys.append(user_key)
        return database_turns[user_key]

    monkeypatch.setattr(
        chat_memory,
        "get_profile",
        lambda: SimpleNamespace(name=active_profile[0]),
    )
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", load_context)

    async def scenario():
        medical_history = await chat_memory.load_history("same-user")
        active_profile[0] = "liturgy"
        liturgy_history = await chat_memory.load_history("same-user")
        return medical_history, liturgy_history

    medical_history, liturgy_history = asyncio.run(scenario())

    assert [turn["content"] for turn in medical_history] == [
        "medical question",
        "medical answer",
    ]
    assert [turn["content"] for turn in liturgy_history] == [
        "liturgy question",
        "liturgy answer",
    ]
    assert queried_keys == ["medical:same-user", "liturgy:same-user"]
    assert set(redis.items_by_key) == {
        f"{settings.REDIS_KEY_PREFIX}:chat_ctx:v4:medical:same-user",
        f"{settings.REDIS_KEY_PREFIX}:chat_ctx:v4:liturgy:same-user",
    }


def test_channels_do_not_share_history_for_the_same_sender(monkeypatch):
    redis = KeyedFakeRedis()
    queries = []

    async def load_context(channel, chat_id, domain, now):
        queries.append((channel, chat_id, domain))
        return [
            (
                f"{channel} question",
                f"{channel} answer",
                now,
            )
        ]

    monkeypatch.setattr(
        chat_memory,
        "get_profile",
        lambda: SimpleNamespace(name="medical"),
    )
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_context_window", load_context)

    async def scenario():
        zalo = await chat_memory.load_history("same-user")
        telegram = await chat_memory.load_history("telegram:same-user")
        return zalo, telegram

    zalo_history, telegram_history = asyncio.run(scenario())

    assert [turn["content"] for turn in zalo_history] == [
        "zalo question",
        "zalo answer",
    ]
    assert [turn["content"] for turn in telegram_history] == [
        "telegram question",
        "telegram answer",
    ]
    assert queries == [
        ("zalo", "same-user", "medical"),
        ("telegram", "same-user", "medical"),
    ]
    assert len(redis.items_by_key) == 2


@pytest.mark.parametrize("failure_source", ["redis", "postgres"])
def test_reset_raises_if_either_store_delete_fails(monkeypatch, failure_source):
    redis = FakeRedis()
    redis_delete = AsyncMock(
        side_effect=RuntimeError("redis delete failed")
        if failure_source == "redis"
        else None
    )
    redis.delete = redis_delete
    postgres_delete = AsyncMock(
        side_effect=RuntimeError("postgres delete failed")
        if failure_source == "postgres"
        else None
    )
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "delete_chat_turns", postgres_delete)

    with pytest.raises(RuntimeError):
        asyncio.run(chat_memory.clear_history("test-user"))

    redis_delete.assert_awaited_once_with(chat_memory._memory_key("test-user"))
    postgres_delete.assert_awaited_once_with(chat_memory._key("test-user"))


def test_reset_clears_both_stores_and_history_is_not_restored(monkeypatch):
    redis = FakeRedis()
    redis.items = [
        json.dumps({"role": "user", "content": "old question"}),
        json.dumps({"role": "assistant", "content": "old answer"}),
    ]
    database_turns = [("old question", "old answer")]

    async def delete_turns(_user_key):
        database_turns.clear()

    load_recent = AsyncMock(side_effect=lambda *_args, **_kwargs: list(database_turns))
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "delete_chat_turns", delete_turns)
    monkeypatch.setattr(chat_memory, "load_context_window", load_recent)

    async def scenario():
        await chat_memory.clear_history("test-user")
        return await chat_memory.load_history("test-user")

    assert asyncio.run(scenario()) == []
    assert redis.items == []
    assert redis.deleted_key == chat_memory._memory_key("test-user")
    assert database_turns == []
    assert redis.eval_calls == 0
    load_recent.assert_awaited_once()
