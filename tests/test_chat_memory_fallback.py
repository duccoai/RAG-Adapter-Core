import asyncio
import json
from unittest.mock import AsyncMock

from app.core.config import settings
from app.services import chat_memory


class FakeRedis:
    def __init__(self):
        self.items = []
        self.expiry = None

    async def lrange(self, _key, _start, _end):
        return list(self.items)

    async def eval(self, _script, _numkeys, _key, expiry, *items):
        if not self.items:
            self.items.extend(items)
            self.expiry = int(expiry)
        return list(self.items)


def test_cache_miss_restores_recent_postgres_turns_in_order(monkeypatch):
    redis = FakeRedis()
    turns = [(f"q{i}", f"a{i}") for i in range(1, 6)]
    load_recent = AsyncMock(return_value=turns)
    monkeypatch.setattr(chat_memory, "get_redis", lambda: redis)
    monkeypatch.setattr(chat_memory, "load_recent_chat_turns", load_recent)
    user_key = "test-user"

    async def scenario():
        history = await chat_memory.load_history(user_key)
        cached_history = await chat_memory.load_history(user_key)
        return history, cached_history

    history, cached_history = asyncio.run(scenario())
    expected = [
        message
        for question, answer in turns
        for message in (
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        )
    ]

    assert history == expected
    assert cached_history == expected
    assert [json.loads(item) for item in redis.items] == expected
    assert redis.expiry == settings.REDIS_MEMORY_TTL_SECONDS
    load_recent.assert_awaited_once_with(
        user_key,
        limit=settings.REDIS_MEMORY_MAX_TURNS,
        within_seconds=settings.REDIS_MEMORY_TTL_SECONDS,
    )
