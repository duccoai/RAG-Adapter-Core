from pathlib import Path

from app.domain.schema_factory import get_answer_model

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
