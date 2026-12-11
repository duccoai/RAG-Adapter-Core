import asyncio
from pathlib import Path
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


def test_scope_question_matching_is_case_insensitive_without_listing_patterns(
    liturgy_profile,
):
    assert rag_engine.classify_scope_question("Có BAO NHIÊU nhà thờ?") == "count"
    assert rag_engine.classify_scope_question("DANH SÁCH nhà thờ") is None


@pytest.mark.parametrize(
    "query",
    [
        "Tôi đang ghi xliệt kêy vào tài liệu.",
        "Tôi đang ghi xbao nhiêuy vào tài liệu.",
    ],
)
def test_scope_question_matching_respects_phrase_boundaries(liturgy_profile, query):
    assert rag_engine.classify_scope_question(query) is None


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
    assert result.notices == []
    assert result.answer.count(liturgy_profile.scope_limits.count_refusal_message) == 1
    assert not any(character.isdigit() for character in result.answer)
    retrieve.assert_not_awaited()
    generate.assert_not_awaited()


def test_retrieval_limit_uses_default_top_k_and_one_fixed_notice(liturgy_profile):
    notice = liturgy_profile.scope_limits.list_notice
    matches = [
        {
            "content": "Giờ lễ",
            "similarity": 0.9,
            "metadata": {"source": "liturgy.pdf"},
        }
    ] * liturgy_profile.scope_limits.default_top_k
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
        result = asyncio.run(rag_engine.answer_query("Thông tin nhà thờ"))

    assert retrieve.await_args.kwargs["top_k"] == liturgy_profile.scope_limits.default_top_k
    assert generate.await_count == 1
    assert result.answer.count(notice) == 0
    assert result.notices == [notice]
    assert result.notices.count(notice) == 1


def test_retrieval_limit_notice_is_omitted_below_top_k(liturgy_profile):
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
        ),
        patch.object(
            rag_engine,
            "generate_answer",
            new_callable=AsyncMock,
            return_value=AnswerBase(answer="Thông tin truy xuất được."),
        ),
    ):
        result = asyncio.run(rag_engine.answer_query("Thông tin nhà thờ"))

    assert result.notices == []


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


def test_default_top_k_is_used_in_cache_key(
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
            "Thông tin nhà thờ",
        )
    )

    assert cache_read.await_args.args[0] == chat_memory_service._cache_key(
        "Thông tin nhà thờ",
        None,
        liturgy_profile.scope_limits.default_top_k,
    )


@pytest.fixture
def medical_profile(monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "medical")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(domain_root))
    profile_module.get_profile.cache_clear()
    schema_factory.get_answer_model.cache_clear()
    try:
        yield profile_module.get_profile()
    finally:
        profile_module.get_profile.cache_clear()
        schema_factory.get_answer_model.cache_clear()


@pytest.mark.parametrize(
    "query",
    [
        "Tổng số nhà thờ là bao nhiêu?",
        "Số lượng giờ lễ ở Tân Định?",
        "Có tất cả bao nhiêu lễ?",
        "How many parishes are listed?",
        "What is the total number of masses?",
    ],
)
def test_default_count_patterns_cover_spec_phrases(liturgy_profile, query):
    assert rag_engine.classify_scope_question(query) == "count"


def test_profile_without_scope_limits_has_no_scope_rules(medical_profile):
    matches = [
        {"content": "Liều dùng", "similarity": 0.9, "metadata": {"source": "drug.pdf"}}
    ] * 10
    with (
        patch.object(rag_engine, "rewrite_query", new_callable=AsyncMock, return_value="q"),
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
            return_value=AnswerBase(answer="Liều theo tài liệu."),
        ),
    ):
        result = asyncio.run(
            rag_engine.answer_query("Liều paracetamol bao nhiêu mg?")
        )

    assert medical_profile.scope_limits is None
    assert rag_engine.classify_scope_question("Liều paracetamol bao nhiêu mg?") is None
    assert retrieve.await_args.kwargs["top_k"] == 3
    assert result.notices == []
    assert result.answer == "Liều theo tài liệu."


def test_chat_memory_top_k_default_follows_profile(medical_profile, monkeypatch):
    monkeypatch.setattr(chat_memory_service, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_memory_service, "_get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())
    answer = AsyncMock(return_value=AnswerBase(answer="Trả lời tham khảo từ tài liệu."))
    monkeypatch.setattr(chat_memory_service, "answer_query", answer)

    asyncio.run(chat_memory_service.answer_with_memory("user-1", "Liều dùng?"))

    assert answer.await_args.kwargs["top_k"] == 3


def test_liturgy_prompt_uses_neutral_listing_wording(liturgy_profile):
    prompt = liturgy_profile.system_instruction

    assert "một số nhà thờ" in prompt
    assert "các nhà thờ sau" in prompt
    assert "không viết như thể đó là danh sách đầy đủ" in prompt
