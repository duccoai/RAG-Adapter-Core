import asyncio
from datetime import datetime, timezone

import pytest

from scripts.evaluate import (
    _count_answer_has_scope_caveat,
    _dataset_path,
    _matches_expected_section,
    _percentile,
    _print_answer_policy_report,
    _print_report,
    evaluate_questions,
    summarize_results,
)


def test_dataset_path_uses_domain_profile():
    assert _dataset_path("dev", "medical").name == "dev.jsonl"
    assert _dataset_path("dev", "medical").parent.name == "medical"
    assert _dataset_path("test", "liturgy").as_posix().endswith(
        "eval/liturgy/test.jsonl"
    )


def test_load_dataset_rejects_invalid_expected_scope(tmp_path):
    path = tmp_path / "invalid.jsonl"
    path.write_text(
        '{"question":"q","answerable":true,"expected_sections":["Section"],'
        '"expected_scope":"other"}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="expected_scope"):
        from scripts.evaluate import load_dataset

        load_dataset(path)


def test_load_liturgy_split_requires_expected_scope(tmp_path):
    path = tmp_path / "liturgy" / "dev.jsonl"
    path.parent.mkdir()
    path.write_text(
        '{"question":"q","answerable":true,"expected_sections":["Section"]}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="expected_scope"):
        from scripts.evaluate import load_dataset

        load_dataset(path)


def test_matches_expected_document_section_from_headers():
    match = {
        "metadata": {
            "headers": {
                "h1": "BÀI 3. HO",
                "h2": "Ho khan",
            }
        }
    }

    assert _matches_expected_section(match, ["BÀI 3. HO"])
    assert not _matches_expected_section(match, ["BÀI 4. ĐAU HỌNG"])


def test_matches_expected_document_section_from_h4():
    match = {"metadata": {"headers": {"h4": "Liều dùng theo cân nặng"}}}

    assert _matches_expected_section(match, ["Liều dùng theo cân nặng"])
    assert not _matches_expected_section(match, ["Chống chỉ định"])


def test_evaluation_metrics_and_refusal_rates():
    rows = [
        {
            "question": "first",
            "answerable": True,
            "expected_sections": ["Mục A"],
            "question_type": "direct",
        },
        {"question": "second", "answerable": True, "expected_sections": ["Mục A"]},
        {"question": "third", "answerable": True, "expected_sections": ["Mục A"]},
        {
            "question": "out of scope",
            "answerable": False,
            "expected_sections": [],
            "question_type": "out_of_scope",
            "out_of_scope_reason": "outside_domain",
        },
        {"question": "also out of scope", "answerable": False, "expected_sections": []},
    ]
    retrieved = {
        "first": [
            {"metadata": {"headers": {"h1": "Mục khác"}}},
            {"metadata": {"headers": {"h1": "Mục A"}}},
        ],
        "second": [],
        "third": [{"metadata": {"headers": {"h1": "Mục A"}}}],
        "out of scope": [],
        "also out of scope": [{"metadata": {"headers": {"h1": "Mục A"}}}],
    }
    calls = []

    async def fake_retrieve(*, query, top_k, similarity_threshold):
        calls.append((query, top_k, similarity_threshold))
        return retrieved[query]

    results = asyncio.run(evaluate_questions(rows, fake_retrieve, threshold=0.42))
    summary = summarize_results(results)

    assert calls == [(row["question"], 3, 0.42) for row in rows]
    assert results[0]["question_type"] == "direct"
    assert results[3]["out_of_scope_reason"] == "outside_domain"
    assert summary["hit_at_3"] == 2 / 3
    assert summary["mrr"] == (1 / 2 + 0 + 1) / 3
    assert summary["correct_refusal_rate"] == 1 / 2
    assert summary["false_refusal_rate"] == 1 / 3
    assert summary["p50_ms"] >= 0
    assert summary["p95_ms"] >= summary["p50_ms"]


def test_policy_question_types_use_answer_metrics_not_primary_hit_at_3():
    summary = summarize_results(
        [
            {
                "answerable": True,
                "has_context": True,
                "first_relevant_rank": 1,
                "latency_ms": 1.0,
                "question_type": "direct",
            },
            {
                "answerable": True,
                "has_context": False,
                "first_relevant_rank": None,
                "latency_ms": 2.0,
                "question_type": "listing",
            },
            {
                "answerable": True,
                "has_context": True,
                "first_relevant_rank": 1,
                "latency_ms": 3.0,
                "question_type": "count",
            },
            {
                "answerable": False,
                "has_context": False,
                "first_relevant_rank": None,
                "latency_ms": 4.0,
            },
        ]
    )

    assert summary["retrieval_answerable_count"] == 1
    assert summary["hit_at_3"] == 1.0
    assert summary["mrr"] == 1.0
    assert summary["false_refusals"] == 0
    assert summary["false_refusal_rate"] == 0.0


def test_answer_output_reports_scope_notice_and_count_rule_rates(capsys):
    results = [
        {
            "expected_scope": "lookup",
            "answerable": True,
            "generated_answer": "Giờ lễ tại nhà thờ.",
        },
        {
            "expected_scope": "listing",
            "answerable": True,
            "generated_answer": "Danh sách. Lưu ý giới hạn.",
        },
        {
            "expected_scope": "listing",
            "answerable": True,
            "generated_answer": "Danh sách.",
        },
        {
            "expected_scope": "count",
            "answerable": True,
            "generated_answer": "Có một số kết quả tìm được trong tài liệu.",
        },
        {
            "expected_scope": "count",
            "answerable": True,
            "generated_answer": "Có 3 nhà thờ.",
        },
    ]

    _print_answer_policy_report(
        results,
        listing_notice="Lưu ý giới hạn.",
    )
    output = capsys.readouterr().out

    assert "Lookup" in output
    assert "Listing" in output
    assert "Count" in output
    assert output.count("50.0% (1/2)") == 2
    assert "1/2" in output
    assert "Count cần chấm thủ công" in output
    assert _count_answer_has_scope_caveat(
        "Có một số kết quả tìm được.",
        "Lưu ý giới hạn.",
    )
    assert _count_answer_has_scope_caveat(
        "Có 3 nhà thờ.",
        "Có 3 nhà thờ.",
    )
    assert not _count_answer_has_scope_caveat("Có 3 nhà thờ.", "Lưu ý giới hạn.")


def test_evaluate_collects_answers_without_primary_retrieval_for_policy_groups():
    rows = [
        {
            "question": "Liệt kê nhà thờ",
            "answerable": True,
            "expected_sections": ["Mục A"],
            "question_type": "listing",
        },
        {
            "question": "Có bao nhiêu nhà thờ?",
            "answerable": True,
            "expected_sections": ["Mục A"],
            "question_type": "count",
        },
    ]
    calls = []
    retrieval_calls = []

    async def fake_retrieve(*, query, top_k, similarity_threshold):
        retrieval_calls.append(query)
        return []

    async def fake_answer(query, history):
        calls.append((query, history))
        return "Kết quả. Lưu ý giới hạn." if "Liệt kê" in query else "Không thể đếm."

    results = asyncio.run(
        evaluate_questions(
            rows,
            fake_retrieve,
            threshold=0.5,
            answer_question_fn=fake_answer,
        )
    )

    assert calls == [(row["question"], None) for row in rows]
    assert retrieval_calls == []
    assert [result["generated_answer"] for result in results] == [
        "Kết quả. Lưu ý giới hạn.",
        "Không thể đếm.",
    ]


def test_evaluate_rewrites_follow_up_query_when_rewriter_is_supplied():
    rows = [
        {
            "question": "Còn giờ lễ ở đó?",
            "history": [{"role": "user", "content": "Nhà thờ Tam Hà"}],
            "answerable": True,
            "expected_sections": ["Nhà thờ Tam Hà"],
        }
    ]
    rewrite_calls = []
    retrieve_calls = []

    async def fake_rewrite(query, history):
        rewrite_calls.append((query, history))
        return "Giờ lễ nhà thờ Tam Hà"

    async def fake_retrieve(*, query, top_k, similarity_threshold):
        retrieve_calls.append((query, top_k, similarity_threshold))
        return [{"metadata": {"headers": {"h4": "Nhà thờ Tam Hà"}}}]

    results = asyncio.run(
        evaluate_questions(
            rows,
            fake_retrieve,
            threshold=0.64,
            rewrite_query_fn=fake_rewrite,
        )
    )

    assert rewrite_calls == [(rows[0]["question"], rows[0]["history"])]
    assert retrieve_calls == [("Giờ lễ nhà thờ Tam Hà", 3, 0.64)]
    assert results[0]["first_relevant_rank"] == 1


def test_multiturn_dataset_has_histories_and_expected_sections():
    from scripts.evaluate import load_dataset

    for domain in ("liturgy", "medical"):
        rows = load_dataset(_dataset_path("multiturn", domain))

        assert rows
        assert all(row["history"] for row in rows)
        assert all("expected_sections" in row for row in rows)
        assert any(row.get("question_type") == "followup" for row in rows)


def test_group_report_separates_followup_rows(capsys):
    from scripts.evaluate import _print_group_report

    results = [
        {
            "answerable": True,
            "has_context": True,
            "first_relevant_rank": 1,
            "question_type": "followup",
            "out_of_scope_reason": None,
        },
        {
            "answerable": True,
            "has_context": False,
            "first_relevant_rank": None,
            "question_type": "follow_up",
            "out_of_scope_reason": None,
        },
        {
            "answerable": False,
            "has_context": False,
            "first_relevant_rank": None,
            "question_type": "followup",
            "out_of_scope_reason": "outside_domain",
        },
    ]

    _print_group_report(results)
    output = capsys.readouterr().out

    assert "Follow-up" in output
    assert "50.0%" in output
    assert "100.0% (1/1)" in output


def test_liturgy_scope_datasets_have_valid_labels_and_minimum_policy_samples():
    from collections import Counter

    from scripts.evaluate import load_dataset

    for split in ("dev", "test", "Eval_liturgy_seed"):
        rows = load_dataset(_dataset_path(split, "liturgy"))
        counts = Counter(row["expected_scope"] for row in rows)

        assert set(counts) == {"lookup", "listing", "count"}
        assert counts["listing"] >= 8
        assert counts["count"] >= 8

        if split in {"dev", "test"}:
            answerable_counts = Counter(
                row["expected_scope"] for row in rows if row["answerable"]
            )
            assert answerable_counts["listing"] >= 8
            assert answerable_counts["count"] >= 8


def test_group_report_separates_out_of_scope_reasons_and_aggregation(capsys):
    results = [
        {
            "answerable": False,
            "has_context": False,
            "first_relevant_rank": None,
            "question_type": "out_of_scope",
            "out_of_scope_reason": "outside_domain",
        },
        {
            "answerable": False,
            "has_context": True,
            "first_relevant_rank": None,
            "question_type": "out_of_scope",
            "out_of_scope_reason": "missing_church",
        },
        {
            "answerable": True,
            "has_context": True,
            "first_relevant_rank": 2,
            "question_type": "aggregation",
            "out_of_scope_reason": None,
        },
        {
            "answerable": True,
            "has_context": True,
            "first_relevant_rank": None,
            "question_type": "aggregation",
            "out_of_scope_reason": None,
        },
    ]

    from scripts.evaluate import _print_group_report

    _print_group_report(results)
    output = capsys.readouterr().out

    assert "Ngoài miền" in output
    assert "Nhà thờ không có trong tài liệu" in output
    assert "Aggregation" in output
    assert "50.0%" in output


def test_summary_uses_hit_mrr_and_refusal_rate_denominators():
    results = [
        {"answerable": True, "has_context": True, "first_relevant_rank": 1, "latency_ms": 1.0},
        {"answerable": True, "has_context": True, "first_relevant_rank": 2, "latency_ms": 2.0},
        {"answerable": True, "has_context": True, "first_relevant_rank": 3, "latency_ms": 3.0},
        {"answerable": True, "has_context": False, "first_relevant_rank": None, "latency_ms": 4.0},
        {"answerable": False, "has_context": False, "first_relevant_rank": None, "latency_ms": 5.0},
        {"answerable": False, "has_context": True, "first_relevant_rank": None, "latency_ms": 6.0},
    ]

    summary = summarize_results(results)

    assert summary["hit_at_3"] == 3 / 4
    assert summary["mrr"] == (1 + 1 / 2 + 1 / 3) / 4
    assert summary["correct_refusals"] == 1
    assert summary["correct_refusal_rate"] == 1 / 2
    assert summary["false_refusals"] == 1
    assert summary["false_refusal_rate"] == 1 / 4


def test_percentile_interpolates_between_measurements():
    assert _percentile([10.0, 20.0, 30.0, 40.0], 0.5) == 25.0


def test_report_includes_run_metadata_and_threshold(capsys):
    summary = {
        "question_count": 1,
        "answerable_count": 1,
        "out_of_scope_count": 0,
        "retrieval_answerable_count": 1,
        "hit_at_3": 1.0,
        "mrr": 1.0,
        "correct_refusal_rate": 0.0,
        "correct_refusals": 0,
        "false_refusal_rate": 0.0,
        "false_refusals": 0,
        "p50_ms": 12.5,
        "p95_ms": 12.5,
    }

    _print_report(
        summary,
        results=[
            {
                "answerable": True,
                "has_context": True,
                "first_relevant_rank": 1,
                "question_type": "listing",
                "generated_answer": "Danh sách. Lưu ý giới hạn.",
            },
            {
                "answerable": True,
                "has_context": False,
                "first_relevant_rank": None,
                "question_type": "count",
                "generated_answer": "Không thể đếm.",
            },
        ],
        domain_profile="medical",
        split="test",
        database="medical_eval",
        threshold=0.42,
        embedding_model="embedding-model",
        commit="abc1234",
        run_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        listing_notice="Lưu ý giới hạn.",
    )
    output = capsys.readouterr().out

    assert "2026-" in output
    assert "abc1234" in output
    assert "embedding-model" in output
    assert "medical_eval" in output
    assert "eval/medical/test.jsonl" in output
    assert "0.420" in output
    assert "Độ trễ p95" in output
    assert "Tỷ lệ thông báo theo expected_scope" in output
    assert "100.0% (1/1)" in output
