import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.domain import profile as profile_module
from app.domain import schema_factory
from app.schemas.answer import AnswerBase
from app.services import chat_memory_service, rag_engine


@pytest.fixture
def liturgy_profile(monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "liturgy")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(domain_root))
    profile_module.get_profile.cache_clear()
    schema_factory.get_answer_model.cache_clear()
    try:
        yield profile_module.get_profile()
    finally:
        profile_module.get_profile.cache_clear()
        schema_factory.get_answer_model.cache_clear()


def test_scope_question_matching_is_case_insensitive_and_count_has_priority(
    liturgy_profile,
):
    assert (
        rag_engine.classify_scope_question(
            "Liệt kê các nhà thờ có bao nhiêu?"
        )
        == "count"
    )
    assert rag_engine.classify_scope_question("DANH SÁCH nhà thờ") == "listing"


def test_scope_question_matching_respects_phrase_boundaries(liturgy_profile):
    assert rag_engine.classify_scope_question(
        "Tôi đang ghi từ liệt kêx vào tài liệu."
    ) is None


def test_scope_question_matching_is_disabled_without_profile_configuration(
    monkeypatch,
):
    monkeypatch.setattr(
        rag_engine,
        "get_profile",
        lambda: SimpleNamespace(scope_limits=None),
    )

    assert rag_engine.classify_scope_question("Liệt kê các nhà thờ") is None


def test_count_question_returns_fixed_refusal_without_retrieval_or_llm(
    liturgy_profile,
):
    with (
        patch.object(rag_engine, "retrieve_contexts", new_callable=AsyncMock) as retrieve,
        patch.object(rag_engine, "generate_answer", new_callable=AsyncMock) as generate,
    ):
        result = asyncio.run(
            rag_engine.answer_query("Có bao nhiêu nhà thờ trong tài liệu?")
        )

    assert result.answer == liturgy_profile.scope_limits.count_refusal_message
    assert result.sources == []
    assert not any(character.isdigit() for character in result.answer)
    retrieve.assert_not_awaited()
    generate.assert_not_awaited()


def test_listing_uses_profile_top_k_and_one_fixed_notice(liturgy_profile):
    notice = liturgy_profile.scope_limits.listing_notice
    matches = [
        {
            "content": "Giờ lễ",
            "similarity": 0.9,
            "metadata": {"source": "liturgy.pdf"},
        }
    ]
    with (
        patch.object(
            rag_engine,
            "retrieve_contexts",
            new_callable=AsyncMock,
            return_value=matches,
        ) as retrieve,
        patch.object(
            rag_engine,
            "generate_answer",
            new_callable=AsyncMock,
            return_value=AnswerBase(
                answer=f"Nhà thờ A.\n\n{notice}\n\n{notice}",
                notices=["LLM-selected notice"],
            ),
        ) as generate,
    ):
        result = asyncio.run(rag_engine.answer_query("Liệt kê các nhà thờ"))

    assert retrieve.await_args.kwargs["top_k"] == liturgy_profile.scope_limits.list_top_k
    assert generate.await_count == 1
    assert notice not in result.answer
    assert result.notices == [notice]


def test_count_questions_bypass_cache_and_cache_writes(liturgy_profile, monkeypatch):
    monkeypatch.setattr(
        chat_memory_service,
        "load_history",
        AsyncMock(return_value=[]),
    )
    cached = AsyncMock(return_value=None)
    cache_write = AsyncMock()
    query = AsyncMock(
        return_value=AnswerBase(
            answer=liturgy_profile.scope_limits.count_refusal_message
        )
    )
    monkeypatch.setattr(chat_memory_service, "_get_cached", cached)
    monkeypatch.setattr(chat_memory_service, "_set_cached", cache_write)
    monkeypatch.setattr(chat_memory_service, "answer_query", query)
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())

    asyncio.run(
        chat_memory_service.answer_with_memory(
            "user-1",
            "Có bao nhiêu nhà thờ?",
        )
    )

    cached.assert_not_awaited()
    cache_write.assert_not_awaited()


def test_listing_question_uses_profile_top_k_in_cache_key(
    liturgy_profile, monkeypatch
):
    monkeypatch.setattr(
        chat_memory_service,
        "load_history",
        AsyncMock(return_value=[]),
    )
    cache_read = AsyncMock(return_value=None)
    monkeypatch.setattr(chat_memory_service, "_get_cached", cache_read)
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(
        chat_memory_service,
        "answer_query",
        AsyncMock(return_value=AnswerBase(answer="Một số nhà thờ.")),
    )
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())

    asyncio.run(
        chat_memory_service.answer_with_memory(
            "user-1",
            "Liệt kê các nhà thờ",
        )
    )

    assert cache_read.await_args.args[0] == chat_memory_service._cache_key(
        "Liệt kê các nhà thờ",
        None,
        liturgy_profile.scope_limits.list_top_k,
    )
