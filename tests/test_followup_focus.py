import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.db.redis_cache import close_redis, get_redis
from app.domain.schema_factory import get_answer_model
from app.schemas.answer import answer_focus
from app.services import chat_memory, chat_memory_service, rag_engine
from app.services.chat_memory import _turn_messages, append_turn, load_history

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_liturgy_answer_model_has_optional_focus_field():
    field = get_answer_model("liturgy").model_fields["focus"]

    assert field.annotation is str
    assert field.default == ""


def test_other_domains_do_not_define_focus_field():
    assert "focus" not in get_answer_model("medical").model_fields
    assert "focus" not in get_answer_model("default").model_fields


def test_answer_without_focus_validates_with_empty_focus():
    # Câu trả lời đã cache trước khi có trường focus vẫn đọc được
    result = get_answer_model("liturgy").model_validate_json(
        '{"answer": "Đức Bà Sài Gòn có lễ lúc 19:00 Chúa nhật.", "sources": []}'
    )

    assert result.focus == ""


def test_liturgy_prompt_instructs_focus_field():
    prompt = (PROJECT_ROOT / "config/domains/liturgy/prompts/system.md").read_text(encoding="utf-8")

    assert "Điền `focus` bằng tên nhà thờ mà câu trả lời nói tới" in prompt


def test_liturgy_prompt_forbids_listing_non_matching_churches():
    prompt = (PROJECT_ROOT / "config/domains/liturgy/prompts/system.md").read_text(encoding="utf-8")

    assert "Chỉ nêu nhà thờ thoả mãn điều kiện của câu hỏi" in prompt
    assert "Không liệt kê nhà thờ không khớp điều kiện" in prompt


@pytest.mark.parametrize("domain", ["medical", "default"])
def test_church_rule_is_not_applied_to_other_domains(domain):
    prompt = (PROJECT_ROOT / f"config/domains/{domain}/prompts/system.md").read_text(encoding="utf-8")

    assert "nhà thờ" not in prompt.casefold()


def test_answer_focus_reads_declared_field_and_defaults_to_empty():
    answer = get_answer_model("liturgy")(answer="Đức Bà Sài Gòn có lễ lúc 19:00.", focus=" Đức Bà Sài Gòn ")

    assert answer_focus(answer) == "Đức Bà Sài Gòn"
    assert answer_focus(SimpleNamespace(answer="Nghỉ ngơi và uống đủ nước.")) == ""


def test_turn_messages_store_focus_only_on_assistant_turn():
    user_raw, assistant_raw = _turn_messages(
        "Còn giờ lễ?",
        "Đức Bà có lễ 19:00.",
        "Đức Bà Sài Gòn",
    )

    user_turn = json.loads(user_raw)
    assistant_turn = json.loads(assistant_raw)
    assert user_turn["role"] == "user"
    assert user_turn["content"] == "Còn giờ lễ?"
    assert assistant_turn["role"] == "assistant"
    assert assistant_turn["content"] == "Đức Bà có lễ 19:00."
    assert assistant_turn["focus"] == "Đức Bà Sài Gòn"
    assert user_turn["created_at"] == assistant_turn["created_at"]


@pytest.mark.parametrize("focus", [None, ""])
def test_turn_messages_without_focus_keep_legacy_shape(focus):
    _, assistant_raw = _turn_messages("q", "a", focus)

    assistant_turn = json.loads(assistant_raw)
    assert assistant_turn["role"] == "assistant"
    assert assistant_turn["content"] == "a"
    assert "created_at" in assistant_turn


def test_focus_survives_redis_roundtrip(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "focus_test")
    user_id = "focus-roundtrip-user"

    async def scenario():
        try:
            await append_turn(
                user_id,
                question="Còn giờ lễ?",
                answer="Đức Bà có lễ 19:00.",
                focus="Đức Bà Sài Gòn",
            )
            return await load_history(user_id)
        finally:
            await get_redis().delete(chat_memory._memory_key(user_id))
            await close_redis()

    history = asyncio.run(scenario())

    assert history[-1]["role"] == "assistant"
    assert history[-1]["content"] == "Đức Bà có lễ 19:00."
    assert history[-1]["focus"] == "Đức Bà Sài Gòn"
    assert "created_at" in history[-1]


def test_answer_with_memory_persists_focus_from_answer(monkeypatch):
    append = AsyncMock()
    answer = SimpleNamespace(
        urgency_flag=False,
        answer="Đức Bà có lễ 19:00.",
        focus="Đức Bà Sài Gòn",
    )
    monkeypatch.setattr(chat_memory_service, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_memory_service, "_get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "append_turn", append)
    monkeypatch.setattr(chat_memory_service, "answer_query", AsyncMock(return_value=answer))

    asyncio.run(chat_memory_service.answer_with_memory("user", "Nhà thờ đó có lễ buổi tối không?"))

    assert append.await_args.kwargs["focus"] == "Đức Bà Sài Gòn"


def _rewrite_prompt(monkeypatch, history):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    mock_generate = AsyncMock(return_value=MagicMock(text="Đức Bà Sài Gòn có lễ buổi tối không?"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        asyncio.run(rag_engine.rewrite_query("Nhà thờ đó có lễ buổi tối không?", history))
    return mock_generate.call_args.kwargs["contents"]


def test_rewrite_prompt_names_focus_from_last_assistant_turn(monkeypatch):
    history = [
        {"role": "user", "content": "Tôi muốn dự lễ tiếng Anh, nên chọn nhà thờ nào?"},
        {
            "role": "assistant",
            "content": "Nhà thờ Đức Bà Sài Gòn có lễ tiếng Anh lúc 09:30.",
            "focus": "Đức Bà Sài Gòn",
        },
    ]

    prompt = _rewrite_prompt(monkeypatch, history)

    assert "Thực thể đang được nhắc tới: Đức Bà Sài Gòn" in prompt


def test_rewrite_prompt_without_focus_keeps_previous_shape(monkeypatch):
    history = [
        {"role": "user", "content": "Nhà thờ Huyện Sỹ nằm ở đâu?"},
        {"role": "assistant", "content": "Nhà thờ Huyện Sỹ nằm ở Chợ Đũi."},
    ]

    prompt = _rewrite_prompt(monkeypatch, history)

    assert "Thực thể đang được nhắc tới" not in prompt
    assert prompt.endswith("Câu hỏi cuối cùng: Nhà thờ đó có lễ buổi tối không?")


def test_rewrite_prompt_ignores_focus_of_older_assistant_turn(monkeypatch):
    history = [
        {"role": "assistant", "content": "Nhà thờ Huyện Sỹ có lễ 17:30.", "focus": "Huyện Sỹ"},
        {"role": "user", "content": "Còn Đức Bà thì sao?"},
        {"role": "assistant", "content": "Đức Bà có lễ 19:00 Chúa nhật."},
    ]

    prompt = _rewrite_prompt(monkeypatch, history)

    assert "Thực thể đang được nhắc tới" not in prompt
