from types import SimpleNamespace

import pytest

import app.channels.formatting as formatting
from app.channels.formatting import result_to_text
from app.domain.profile import get_profile
from app.schemas.answer import AnswerBase
from app.schemas.medical import MedicalResponseSchema
from app.services.zalo_message import (
    format_zalo_reply,
    split_text,
)

DISCLAIMER = "Lưu ý: Thông tin chỉ mang tính chất tham khảo, không thay thế cho chỉ định trực tiếp từ Bác sĩ."


def _result(**overrides) -> MedicalResponseSchema:
    data = {
        "answer": "Nghỉ ngơi, uống đủ nước và theo dõi nhiệt độ.",
        "recommended_dosage": None,
        "sources": [],
        "disclaimer": DISCLAIMER,
        "urgency_flag": False,
    }
    data.update(overrides)
    return MedicalResponseSchema(**data)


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

def test_format_orders_answer_dosage_sources_disclaimer():
    result = _result(
        recommended_dosage="Paracetamol 500mg mỗi 6 giờ",
        sources=["Hướng dẫn sốt xuất huyết, trang 3"],
    )
    labels = get_profile().labels
    assert labels.dosage is not None

    text = "\n\n".join(format_zalo_reply(result, limit=2000))

    answer_pos = text.index("Nghỉ ngơi")
    dosage_pos = text.index(labels.dosage)
    sources_pos = text.index(labels.sources)
    disclaimer_pos = text.index(DISCLAIMER)
    assert answer_pos < dosage_pos < sources_pos < disclaimer_pos


def test_format_omits_dosage_and_sources_when_empty():
    text = "\n\n".join(format_zalo_reply(_result(), limit=2000))
    labels = get_profile().labels
    assert labels.dosage is not None

    assert labels.dosage not in text
    assert labels.sources not in text
    assert DISCLAIMER in text


def test_format_omits_dosage_when_profile_label_is_none(monkeypatch):
    monkeypatch.setattr(
        formatting,
        "get_profile",
        lambda: SimpleNamespace(
            labels=SimpleNamespace(dosage=None, sources="Sources:")
        ),
    )

    text = result_to_text(_result(recommended_dosage="Paracetamol 500mg"))

    assert "Paracetamol 500mg" not in text


def test_format_only_lists_unique_non_empty_sources_in_order():
    result = _result(sources=["Tài liệu A", "", "Tài liệu B", "Tài liệu A", "  "])

    text = "\n".join(format_zalo_reply(result, limit=2000))

    assert text.count("- Tài liệu A") == 1
    assert text.index("- Tài liệu A") < text.index("- Tài liệu B")
    assert "- \n" not in text and "-  " not in text


def test_format_skips_blank_dosage():
    text = "\n\n".join(format_zalo_reply(_result(recommended_dosage="   "), limit=2000))
    dosage_label = get_profile().labels.dosage
    assert dosage_label is not None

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


def test_result_to_text_formats_sections_without_splitting():
    result = _result(
        recommended_dosage="Paracetamol 500mg",
        sources=["Tài liệu A", "Tài liệu A", "Tài liệu B"],
    )
    labels = get_profile().labels
    assert labels.dosage is not None

    assert result_to_text(result) == (
        "Nghỉ ngơi, uống đủ nước và theo dõi nhiệt độ.\n\n"
        f"{labels.dosage} Paracetamol 500mg\n\n"
        f"{labels.sources}\n- Tài liệu A\n- Tài liệu B\n\n"
        f"{DISCLAIMER}"
    )


def test_format_supports_domain_neutral_answer_without_dosage_field():
    result = AnswerBase(answer="General answer for another domain.", notices=["Notice"])

    assert result_to_text(result) == "General answer for another domain.\n\nNotice"
