import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOP_K = 3
RetrieveFunction = Callable[..., Awaitable[list[dict[str, Any]]]]
RewriteFunction = Callable[[str, list[dict[str, str]]], Awaitable[str]]


def load_dataset(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as dataset_file:
        for line_number, line in enumerate(dataset_file, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: JSON không hợp lệ: {exc}") from exc

            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_number}: mỗi dòng phải là một object JSON.")
            if not isinstance(row.get("question"), str) or not row["question"].strip():
                raise ValueError(f"{path}:{line_number}: thiếu câu hỏi hợp lệ.")
            if not isinstance(row.get("answerable"), bool):
                raise ValueError(f"{path}:{line_number}: 'answerable' phải là boolean.")
            if "history" in row:
                history = row["history"]
                if (
                    not isinstance(history, list)
                    or not history
                    or any(
                        not isinstance(turn, dict)
                        or turn.get("role") not in {"user", "assistant"}
                        or not isinstance(turn.get("content"), str)
                        for turn in history
                    )
                ):
                    raise ValueError(
                        f"{path}:{line_number}: 'history' phải là danh sách "
                        "turn user/assistant có content dạng chuỗi."
                    )
            sections = row.get("expected_sections")
            if (
                not isinstance(sections, list)
                or any(not isinstance(section, str) or not section.strip() for section in sections)
            ):
                raise ValueError(
                    f"{path}:{line_number}: 'expected_sections' phải là danh sách tên mục."
                )
            if row["answerable"] != bool(sections):
                raise ValueError(
                    f"{path}:{line_number}: câu trả lời được phải có mục kỳ vọng; "
                    "câu ngoài phạm vi phải có danh sách mục rỗng."
                )
            rows.append(row)

    if not rows:
        raise ValueError(f"Tập dữ liệu rỗng: {path}")
    if not any(row["answerable"] for row in rows):
        raise ValueError(f"Tập dữ liệu không có câu hỏi trả lời được: {path}")
    if not any(not row["answerable"] for row in rows):
        raise ValueError(f"Tập dữ liệu không có câu hỏi ngoài phạm vi: {path}")
    return rows


def _dataset_path(split: str, domain_profile: str) -> Path:
    return PROJECT_ROOT / "eval" / domain_profile / f"{split}.jsonl"


def _normalize_section(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _matches_expected_section(
    match: dict[str, Any],
    expected_sections: Sequence[str],
) -> bool:
    metadata = match.get("metadata", {})
    headers = metadata.get("headers", {}) if isinstance(metadata, dict) else {}
    if isinstance(headers, dict):
        retrieved_sections = [value for value in headers.values() if isinstance(value, str)]
    elif isinstance(headers, list):
        retrieved_sections = [value for value in headers if isinstance(value, str)]
    else:
        retrieved_sections = []

    retrieved_names = {_normalize_section(section) for section in retrieved_sections}
    return any(_normalize_section(section) in retrieved_names for section in expected_sections)


async def evaluate_questions(
    rows: Sequence[dict[str, Any]],
    retrieve: RetrieveFunction,
    threshold: float,
    rewrite_query_fn: RewriteFunction | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for row in rows:
        started = time.perf_counter()
        query = row["question"]
        history = row.get("history")
        if rewrite_query_fn is not None and history:
            query = await rewrite_query_fn(query, history)
        matches = await retrieve(
            query=query,
            top_k=TOP_K,
            similarity_threshold=threshold,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        relevant_ranks = [
            rank
            for rank, match in enumerate(matches[:TOP_K], start=1)
            if _matches_expected_section(match, row["expected_sections"])
        ]
        results.append(
            {
                "answerable": row["answerable"],
                "has_context": bool(matches),
                "first_relevant_rank": min(relevant_ranks, default=None),
                "latency_ms": latency_ms,
                "question_type": row.get("question_type"),
                "out_of_scope_reason": row.get("out_of_scope_reason"),
            }
        )
    return results


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        raise ValueError("Không thể tính percentile trên danh sách rỗng.")
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def summarize_results(results: Sequence[dict[str, Any]]) -> dict[str, float | int]:
    if not results:
        raise ValueError("Không có kết quả để tổng hợp.")

    answerable = [result for result in results if result["answerable"]]
    out_of_scope = [result for result in results if not result["answerable"]]
    hits = [result for result in answerable if result["first_relevant_rank"] is not None]
    reciprocal_ranks = [
        1 / result["first_relevant_rank"]
        if result["first_relevant_rank"] is not None
        else 0.0
        for result in answerable
    ]
    correct_refusals = sum(not result["has_context"] for result in out_of_scope)
    false_refusals = sum(not result["has_context"] for result in answerable)
    latencies = [result["latency_ms"] for result in results]

    return {
        "question_count": len(results),
        "answerable_count": len(answerable),
        "out_of_scope_count": len(out_of_scope),
        "hit_at_3": len(hits) / len(answerable),
        "mrr": sum(reciprocal_ranks) / len(answerable),
        "correct_refusal_rate": correct_refusals / len(out_of_scope),
        "correct_refusals": correct_refusals,
        "false_refusal_rate": false_refusals / len(answerable),
        "false_refusals": false_refusals,
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
    }


def _print_group_report(results: Sequence[dict[str, Any]]) -> None:
    rows: list[tuple[str, str, str, str, str]] = []
    for reason, label in (
        ("outside_domain", "Ngoài miền"),
        ("missing_church", "Nhà thờ không có trong tài liệu"),
    ):
        group = [
            result
            for result in results
            if not result["answerable"] and result["out_of_scope_reason"] == reason
        ]
        if group:
            refusals = sum(not result["has_context"] for result in group)
            rows.append(
                (
                    label,
                    str(len(group)),
                    "—",
                    "—",
                    f"{refusals / len(group):.1%} ({refusals}/{len(group)})",
                )
            )

    aggregation = [
        result
        for result in results
        if result["answerable"] and result["question_type"] == "aggregation"
    ]
    if aggregation:
        hits = [
            result
            for result in aggregation
            if result["first_relevant_rank"] is not None
        ]
        reciprocal_ranks = [
            1 / result["first_relevant_rank"]
            if result["first_relevant_rank"] is not None
            else 0.0
            for result in aggregation
        ]
        rows.append(
            (
                "Aggregation",
                str(len(aggregation)),
                f"{len(hits) / len(aggregation):.1%}",
                f"{sum(reciprocal_ranks) / len(aggregation):.4f}",
                "—",
            )
        )

    if not rows:
        return
    labels = ("Nhóm", "Số câu", "Hit@3", "MRR", "Từ chối đúng")
    widths = [
        max(len(labels[index]), *(len(row[index]) for row in rows))
        for index in range(len(labels))
    ]
    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    print("\nBáo cáo riêng theo nhóm:")
    print(border)
    print("| " + " | ".join(label.ljust(widths[i]) for i, label in enumerate(labels)) + " |")
    print(border)
    for row in rows:
        print("| " + " | ".join(value.ljust(widths[i]) for i, value in enumerate(row)) + " |")
    print(border)


def _git_commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _print_report(
    summary: dict[str, float | int],
    *,
    results: Sequence[dict[str, Any]] = (),
    domain_profile: str,
    split: str,
    database: str,
    threshold: float,
    embedding_model: str,
    commit: str,
    run_at: datetime,
    query_rewrite_enabled: bool = False,
) -> None:
    answerable_count = int(summary["answerable_count"])
    out_of_scope_count = int(summary["out_of_scope_count"])
    rows = [
        ("Ngày chạy", run_at.astimezone().isoformat(timespec="seconds")),
        ("Mã commit", commit),
        ("Model embedding", embedding_model),
        ("PostgreSQL database", database),
        ("Tập dữ liệu", f"eval/{domain_profile}/{split}.jsonl"),
        ("Query rewrite", "bật" if query_rewrite_enabled else "tắt"),
        ("Ngưỡng similarity", f"{threshold:.3f}"),
        ("Số câu hỏi", str(summary["question_count"])),
        (
            "Hit@3 (câu trả lời được)",
            f"{float(summary['hit_at_3']):.1%}",
        ),
        ("MRR (câu trả lời được)", f"{float(summary['mrr']):.4f}"),
        (
            "Từ chối đúng (trên ngoài phạm vi)",
            f"{float(summary['correct_refusal_rate']):.1%} "
            f"({summary['correct_refusals']}/{out_of_scope_count})",
        ),
        (
            "Từ chối nhầm (trên câu trả lời được)",
            f"{float(summary['false_refusal_rate']):.1%} "
            f"({summary['false_refusals']}/{answerable_count})",
        ),
        ("Độ trễ p50", f"{float(summary['p50_ms']):.1f} ms"),
        ("Độ trễ p95", f"{float(summary['p95_ms']):.1f} ms"),
    ]
    label_width = max(len(label) for label, _ in rows)
    value_width = max(len(value) for _, value in rows)
    border = f"+-{'-' * label_width}-+-{'-' * value_width}-+"
    print(border)
    print(f"| {'Chỉ số':<{label_width}} | {'Giá trị':<{value_width}} |")
    print(border)
    for label, value in rows:
        print(f"| {label:<{label_width}} | {value:<{value_width}} |")
    print(border)
    _print_group_report(results)


def configure_local_database(database: str | None) -> None:
    """Trỏ cấu hình PostgreSQL về localhost (và database tùy chọn) trước khi dùng pgvector."""
    os.environ["POSTGRES_SERVER"] = "localhost"
    if database:
        os.environ["POSTGRES_DB"] = database
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    from app.core.config import settings

    settings.POSTGRES_SERVER = "localhost"
    if database:
        settings.POSTGRES_DB = database


async def _run_local_evaluation(
    rows: Sequence[dict[str, Any]],
    threshold: float,
    database: str | None,
) -> tuple[list[dict[str, Any]], str, str]:
    configure_local_database(database)

    from app.core.config import settings
    from app.db.pgvector_store import close_db_pool
    from app.services.rag_engine import retrieve_contexts, rewrite_query

    try:
        results = await evaluate_questions(
            rows,
            retrieve_contexts,
            threshold,
            rewrite_query_fn=(
                rewrite_query if settings.QUERY_REWRITE_ENABLED else None
            ),
        )
    finally:
        await close_db_pool()
    return results, settings.EMBEDDING_MODEL, settings.POSTGRES_DB


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Đánh giá truy xuất tài liệu bằng PostgreSQL/pgvector trên localhost."
    )
    parser.add_argument(
        "--split",
        choices=("dev", "test", "multiturn"),
        default="test",
        help="Chọn dev để tuning; test là hold-out và chỉ nên chạy đánh giá cuối.",
    )
    parser.add_argument(
        "--query-rewrite",
        choices=("on", "off"),
        default=None,
        help="Bật/tắt viết lại câu hỏi có history; mặc định dùng QUERY_REWRITE_ENABLED.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help=(
            "Ngưỡng similarity truyền vào retrieve_contexts. Không truyền thì dùng "
            "SIMILARITY_THRESHOLD hoặc retrieval.similarity_threshold của domain profile."
        ),
    )
    parser.add_argument(
        "--database",
        help="Tên PostgreSQL database trên localhost (mặc định lấy từ cấu hình .env).",
    )
    args = parser.parse_args()
    if args.threshold is not None and (
        not math.isfinite(args.threshold) or not -1 <= args.threshold <= 1
    ):
        parser.error("--threshold phải là số hữu hạn trong khoảng -1 đến 1.")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from app.core.config import settings
    from app.services.rag_engine import resolve_similarity_threshold

    if args.query_rewrite is not None:
        settings.QUERY_REWRITE_ENABLED = args.query_rewrite == "on"
    threshold = resolve_similarity_threshold(args.threshold)
    domain_profile = settings.DOMAIN_PROFILE
    dataset_path = _dataset_path(args.split, domain_profile)
    dataset = load_dataset(dataset_path)
    results, embedding_model, database = asyncio.run(
        _run_local_evaluation(dataset, threshold, args.database)
    )
    _print_report(
        summarize_results(results),
        results=results,
        domain_profile=domain_profile,
        split=args.split,
        database=database,
        threshold=threshold,
        embedding_model=embedding_model,
        commit=_git_commit(),
        run_at=datetime.now().astimezone(),
        query_rewrite_enabled=settings.QUERY_REWRITE_ENABLED,
    )


if __name__ == "__main__":
    main()
