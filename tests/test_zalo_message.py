from pathlib import Path
from types import SimpleNamespace

import pytest

import app.channels.formatting as formatting
import app.domain.schema_factory as schema_factory
from app.core.config import settings
from app.channels.formatting import result_to_text
from app.domain import profile as profile_module
from app.domain.registry import clear_profile_cache
from app.domain.profile import get_profile
from app.schemas.answer import AnswerBase
from app.services.zalo_message import (
    format_zalo_reply,
    split_text,
)


@pytest.fixture
def profile_with_dosage_field(monkeypatch):
    profile = profile_module.DomainProfile.model_validate(
        {
            **profile_module.get_profile().model_dump(),
            "answer_schema": {
                "recommended_dosage": {"type": "string", "default": None}
            },
            "channel_fields": [
                {"field": "recommended_dosage", "label": "Liều khuyến nghị:"}
            ],
        }
    )
    monkeypatch.setattr(formatting, "get_profile", lambda: profile)
    monkeypatch.setattr(schema_factory, "get_profile", lambda: profile)
    return profile


def _result(**overrides) -> SimpleNamespace:
    data = {
        "answer": "Nghỉ ngơi, uống đủ nước và theo dõi nhiệt độ.",
        "recommended_dosage": None,
        "sources": [],
        "urgency_flag": False,
        "notices": [],
    }
    data.update(overrides)
    return SimpleNamespace(**data)


# ---------------------------------------------------------------------------
# split_text
# ---------------------------------------------------------------------------

def test_split_text_returns_single_chunk_when_short():
    assert split_text("Xin chào", 50) == ["Xin chào"]


def test_split_text_returns_empty_list_for_blank_input():
    assert split_text("   \n  ", 50) == []


def test_split_text_keeps_paragraphs_intact_and_packs_them():
    text = "Đoạn một.\n\nĐoạn hai.\n\nĐoạn ba."

    chunks = split_text(text, 22)

    assert chunks == ["Đoạn một.\n\nĐoạn hai.", "Đoạn ba."]


def test_split_text_falls_back_to_lines_for_long_paragraph():
    text = "dòng A dài\ndòng B dài\ndòng C dài"

    chunks = split_text(text, 12)

    assert chunks == ["dòng A dài", "dòng B dài", "dòng C dài"]
    assert all(len(c) <= 12 for c in chunks)


def test_split_text_hard_cuts_unbreakable_text():
    chunks = split_text("a" * 25, 10)

    assert chunks == ["a" * 10, "a" * 10, "a" * 5]


def test_split_text_never_exceeds_limit_on_mixed_content():
    text = ("Câu hỏi về đau đầu và sốt cao. " * 40).strip()

    chunks = split_text(text, 60)

    assert chunks
    assert all(0 < len(c) <= 60 for c in chunks)


def test_split_text_rejects_non_positive_limit():
    with pytest.raises(ValueError):
        split_text("abc", 0)


# ---------------------------------------------------------------------------
# format_zalo_reply
# ---------------------------------------------------------------------------

def test_format_orders_answer_channel_fields_sources_disclaimer(
    profile_with_dosage_field,
):
    result = _result(
        recommended_dosage="Paracetamol 500mg mỗi 6 giờ",
        sources=["Hướng dẫn sốt xuất huyết, trang 3"],
        notices=["Notice"],
    )
    channel_field = profile_with_dosage_field.channel_fields[0]

    text = "\n\n".join(format_zalo_reply(result, limit=2000))

    answer_pos = text.index("Nghỉ ngơi")
    notice_pos = text.index("Notice")
    field_pos = text.index(channel_field.label)
    sources_pos = text.index(profile_with_dosage_field.labels.sources)
    disclaimer_pos = text.index(profile_with_dosage_field.messages.disclaimer)
    assert answer_pos < notice_pos < field_pos < sources_pos < disclaimer_pos


def test_format_omits_channel_fields_and_sources_when_empty(
    profile_with_dosage_field,
):
    text = "\n\n".join(format_zalo_reply(_result(), limit=2000))
    channel_field = profile_with_dosage_field.channel_fields[0]

    assert channel_field.label not in text
    assert profile_with_dosage_field.labels.sources not in text
    assert profile_with_dosage_field.messages.disclaimer in text


def test_format_omits_fields_not_configured_for_channel(monkeypatch):
    monkeypatch.setattr(
        formatting,
        "get_profile",
        lambda: SimpleNamespace(
            labels=SimpleNamespace(sources="Sources:"),
            channel_fields=[],
        ),
    )

    text = result_to_text(_result(recommended_dosage="Paracetamol 500mg"))

    assert "Paracetamol 500mg" not in text


def test_format_renders_configured_fields_in_order_before_sources_and_disclaimer(
    monkeypatch,
):
    profile = SimpleNamespace(
        labels=SimpleNamespace(sources="Sources:"),
        messages=SimpleNamespace(
            disclaimer="Profile disclaimer",
            no_context="No context",
        ),
        citation=SimpleNamespace(
            document_label="Tài liệu tổng hợp",
            document_url="https://example.com/compiled",
        ),
        channel_fields=[
            SimpleNamespace(field="first_extra", label="First:"),
            SimpleNamespace(field="second_extra", label="Second:"),
        ],
    )
    monkeypatch.setattr(formatting, "get_profile", lambda: profile)
    monkeypatch.setattr(schema_factory, "get_profile", lambda: profile)
    result = SimpleNamespace(
        answer="Answer",
        first_extra="one",
        second_extra="two",
        sources=["Document"],
        disclaimer="",
        notices=["Notice"],
    )

    text = result_to_text(result)

    assert text == (
        "Answer\n\n"
        "Notice\n\n"
        "First: one\n\n"
        "Second: two\n\n"
        "Sources:\n- Document\n- Tài liệu tổng hợp: https://example.com/compiled\n\n"
        "Profile disclaimer"
    )


def test_format_skips_compiled_document_link_for_no_context(monkeypatch):
    profile = SimpleNamespace(
        labels=SimpleNamespace(sources="Sources:"),
        messages=SimpleNamespace(
            no_context="No context",
            disclaimer="",
        ),
        citation=SimpleNamespace(
            document_label="Tài liệu tổng hợp",
            document_url="https://example.com/compiled",
        ),
        channel_fields=[],
    )
    monkeypatch.setattr(formatting, "get_profile", lambda: profile)
    monkeypatch.setattr(schema_factory, "get_profile", lambda: profile)
    result = SimpleNamespace(
        answer="No context",
        sources=["Existing source"],
    )

    text = result_to_text(result)

    assert text == "No context\n\nSources:\n- Existing source"
    assert "Tài liệu tổng hợp" not in text


def test_medical_sources_keep_legacy_format_without_repository_link(monkeypatch):
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "medical")
    monkeypatch.setattr(
        settings,
        "DOMAIN_PROFILE_DIR",
        str(repo_root / "config" / "domains"),
    )
    clear_profile_cache()
    try:
        profile = formatting.get_profile()
        result = _result(sources=["Tài liệu y khoa"])

        assert result_to_text(result) == (
            f"{result.answer}\n\n"
            f"{profile.labels.sources}\n- Tài liệu y khoa\n\n"
            f"{profile.messages.disclaimer}"
        )
        assert profile.citation.document_label is None
        assert profile.citation.document_url is None
    finally:
        clear_profile_cache()


def test_format_only_lists_unique_non_empty_sources_in_order():
    result = _result(sources=["Tài liệu A", "", "Tài liệu B", "Tài liệu A", "  "])

    text = "\n".join(format_zalo_reply(result, limit=2000))

    assert text.count("- Tài liệu A") == 1
    assert text.index("- Tài liệu A") < text.index("- Tài liệu B")
    assert "- \n" not in text and "-  " not in text


def test_format_skips_blank_dosage(profile_with_dosage_field):
    text = "\n\n".join(format_zalo_reply(_result(recommended_dosage="   "), limit=2000))
    dosage_label = profile_with_dosage_field.channel_fields[0].label

    assert dosage_label not in text


def test_format_every_chunk_respects_limit():
    result = _result(
        answer="Nội dung tư vấn khá dài để kiểm tra việc chia tin. " * 20,
        recommended_dosage="Liều dài " * 10,
        sources=[f"Tài liệu số {i}" for i in range(10)],
    )

    chunks = format_zalo_reply(result, limit=120)

    assert len(chunks) > 1
    assert all(0 < len(c) <= 120 for c in chunks)


def test_format_returns_single_message_when_within_limit():
    chunks = format_zalo_reply(_result(), limit=2000)

    assert len(chunks) == 1


def test_result_to_text_formats_sections_without_splitting(
    profile_with_dosage_field,
):
    result = _result(
        recommended_dosage="Paracetamol 500mg",
        sources=["Tài liệu A", "Tài liệu A", "Tài liệu B"],
    )
    profile = profile_with_dosage_field
    channel_field = profile.channel_fields[0]

    assert result_to_text(result) == (
        "Nghỉ ngơi, uống đủ nước và theo dõi nhiệt độ.\n\n"
        f"{channel_field.label} Paracetamol 500mg\n\n"
        f"{profile.labels.sources}\n- Tài liệu A\n- Tài liệu B\n\n"
        f"{profile.messages.disclaimer}"
    )


def test_result_to_text_renders_unique_notices_after_answer():
    notice = "Danh sách có thể chưa đầy đủ."
    result = _result(notices=[notice, notice])

    text = result_to_text(result)

    assert text.count(notice) == 1
    assert text.index(notice) > text.index(result.answer)


def test_format_supports_domain_neutral_answer_without_dosage_field():
    result = AnswerBase(answer="General answer for another domain.")

    assert result_to_text(result) == (
        "General answer for another domain.\n\n"
        f"{get_profile().messages.disclaimer}"
    )
