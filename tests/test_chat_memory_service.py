import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.schemas import answer as answer_schema
from app.services import chat_memory_service


def test_answer_with_memory_defers_default_similarity_threshold(monkeypatch):
    answer_query = AsyncMock(return_value=SimpleNamespace(urgency_flag=False, answer="answer"))
    monkeypatch.setattr(chat_memory_service, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_memory_service, "_get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "answer_query", answer_query)

    asyncio.run(chat_memory_service.answer_with_memory("user", "question"))

    assert answer_query.await_args.kwargs["similarity_threshold"] is None


def test_cache_key_changes_with_profile(monkeypatch):
    monkeypatch.setattr(
        chat_memory_service,
        "get_profile",
        lambda: SimpleNamespace(name="profile-one"),
    )
    first_key = chat_memory_service._cache_key("question", None, 3)

    monkeypatch.setattr(
        chat_memory_service,
        "get_profile",
        lambda: SimpleNamespace(name="profile-two"),
    )
    second_key = chat_memory_service._cache_key("question", None, 3)

    assert first_key != second_key
    assert ":cache:profile-one:" in first_key
    assert ":cache:profile-two:" in second_key


def test_cache_key_changes_with_answer_schema_version(monkeypatch):
    monkeypatch.setattr(
        chat_memory_service,
        "get_profile",
        lambda: SimpleNamespace(name="profile-one"),
    )
    original_version = answer_schema.ANSWER_SCHEMA_VERSION
    first_key = chat_memory_service._cache_key("question", None, 3)

    monkeypatch.setattr(
        answer_schema,
        "ANSWER_SCHEMA_VERSION",
        f"{original_version}-next",
    )
    second_key = chat_memory_service._cache_key("question", None, 3)

    assert first_key != second_key
    assert f":cache:profile-one:{answer_schema.ANSWER_SCHEMA_VERSION}:" in second_key
