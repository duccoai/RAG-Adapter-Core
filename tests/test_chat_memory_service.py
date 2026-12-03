from types import SimpleNamespace

from app.schemas import answer as answer_schema
from app.services import chat_memory_service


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
    first_key = chat_memory_service._cache_key("question", None, 3)

    monkeypatch.setattr(answer_schema, "ANSWER_SCHEMA_VERSION", "v2")
    second_key = chat_memory_service._cache_key("question", None, 3)

    assert first_key != second_key
    assert f":cache:profile-one:{answer_schema.ANSWER_SCHEMA_VERSION}:" in second_key
