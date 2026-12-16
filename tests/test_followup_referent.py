import asyncio
import json

import pytest

from scripts.evaluate import (
    _dataset_path,
    _print_group_report,
    evaluate_questions,
    load_dataset,
)

_OUT_OF_SCOPE_ROW = {
    "question": "Giá vàng hôm nay?",
    "answerable": False,
    "expected_sections": [],
    "question_type": "followup",
    "out_of_scope_reason": "outside_domain",
}


def _followup_row(**extra):
    row = {
        "question": "Còn giờ lễ ở đó?",
        "history": [
            {"role": "user", "content": "Nhà thờ nào có lễ tiếng Anh?"},
            {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn."},
        ],
        "answerable": True,
        "question_type": "followup",
        "expected_sections": ["Mục A"],
    }
    row.update(extra)
    return row


def _write_dataset(tmp_path, rows):
    path = tmp_path / "multiturn.jsonl"
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


def test_load_dataset_rejects_answerable_followup_without_expected_referent(tmp_path):
    path = _write_dataset(tmp_path, [_followup_row(), _OUT_OF_SCOPE_ROW])

    with pytest.raises(ValueError, match="expected_referent"):
        load_dataset(path)


def test_load_dataset_accepts_follow_up_spelling_with_referent(tmp_path):
    path = _write_dataset(
        tmp_path,
        [
            _followup_row(question_type="follow_up", expected_referent=["Mục A"]),
            _OUT_OF_SCOPE_ROW,
        ],
    )

    rows = load_dataset(path)

    assert rows[0]["expected_referent"] == ["Mục A"]


def test_load_dataset_rejects_non_list_excluded_referents(tmp_path):
    path = _write_dataset(
        tmp_path,
        [
            _followup_row(expected_referent=["Mục A"], excluded_referents="Mục B"),
            _OUT_OF_SCOPE_ROW,
        ],
    )

    with pytest.raises(ValueError, match="excluded_referents"):
        load_dataset(path)


def test_out_of_scope_followup_does_not_need_referent(tmp_path):
    path = _write_dataset(tmp_path, [_followup_row(expected_referent=["Mục A"]), _OUT_OF_SCOPE_ROW])

    assert len(load_dataset(path)) == 2


@pytest.mark.parametrize("domain", ["liturgy", "medical"])
def test_committed_multiturn_answerable_followups_have_referents(domain):
    rows = load_dataset(_dataset_path("multiturn", domain))
    followups = [
        row
        for row in rows
        if row.get("question_type") in {"followup", "follow_up"} and row["answerable"]
    ]

    assert followups
    assert all(row.get("expected_referent") for row in followups)


async def _fake_retrieve(*, query, top_k, similarity_threshold):
    return [{"metadata": {"headers": {"h4": "Mục A"}}}]


def _referent_result(row, answer):
    async def answer_question(question, history):
        return answer

    results = asyncio.run(
        evaluate_questions(
            [row],
            _fake_retrieve,
            threshold=0.6,
            answer_question_fn=answer_question,
        )
    )
    return results[0]["referent_correct"]


def test_referent_correct_when_expected_named_and_excluded_absent():
    row = _followup_row(
        expected_referent=["Đức Bà Sài Gòn"],
        excluded_referents=["Huyện Sỹ", "Cầu Kho"],
    )

    assert _referent_result(row, "Nhà thờ Đức Bà Sài Gòn có lễ lúc 19:00.") is True


def test_referent_wrong_when_excluded_church_is_named():
    row = _followup_row(
        expected_referent=["Đức Bà Sài Gòn"],
        excluded_referents=["Huyện Sỹ", "Cầu Kho"],
    )

    assert _referent_result(row, "Đức Bà có lễ 19:00; Huyện Sỹ cũng có lễ.") is False


def test_referent_wrong_when_expected_church_is_missing():
    row = _followup_row(expected_referent=["Đức Bà Sài Gòn"])

    assert _referent_result(row, "Chúa nhật có lễ lúc 19:00.") is False


def test_referent_is_none_without_expected_referent():
    assert _referent_result(_followup_row(), "Bất kỳ câu trả lời nào.") is None


def test_group_report_prints_referent_accuracy(capsys):
    base = {
        "answerable": True,
        "has_context": True,
        "first_relevant_rank": 1,
        "question_type": "followup",
        "out_of_scope_reason": None,
    }
    results = [
        {**base, "referent_correct": True},
        {**base, "referent_correct": False},
    ]

    _print_group_report(results)

    assert "Đúng đối tượng (follow-up có kiểm tra): 1/2 (50.0%)" in capsys.readouterr().out
