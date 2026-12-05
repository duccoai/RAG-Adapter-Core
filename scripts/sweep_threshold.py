"""Quét ngưỡng cosine similarity trên tập đánh giá (mặc định: dev).

Mỗi câu hỏi chỉ được embed đúng 1 lần và truy vấn top-k không lọc ngưỡng.
Các metric cho từng ngưỡng được tính offline từ điểm similarity đã lấy về.
"""

import argparse
import asyncio
import math
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.evaluate import (  # noqa: E402
    TOP_K,
    _dataset_path,
    _matches_expected_section,
    configure_local_database,
    load_dataset,
)

# Không lọc ngưỡng: -1 là cận dưới của cosine similarity, nên vẫn giữ được mọi kết quả khi quét ngưỡng âm.
UNFILTERED_THRESHOLD = -1.0
OUT_OF_SCOPE_GROUPS = (
    ("outside_domain", "Từ chối đúng - Ngoài miền %"),
    ("missing_church", "Từ chối đúng - Thiếu dữ liệu/nhà thờ %"),
)

SearchFunction = Callable[..., Awaitable[list[dict[str, Any]]]]
EmbedFunction = Callable[[str], Awaitable[list[float]]]


@dataclass(frozen=True)
class QuestionProbe:
    answerable: bool
    out_of_scope_reason: str | None
    # (similarity, có khớp mục kỳ vọng) của top-k, sắp xếp giảm dần theo similarity
    matches: tuple[tuple[float, bool], ...]


@dataclass(frozen=True)
class ThresholdMetrics:
    threshold: float
    hit_at_3: float
    false_refusal_rate: float
    group_refusal_rates: dict[str, float | None]
    total_refusal_rate: float | None


async def probe_questions(
    rows: Sequence[dict[str, Any]],
    embed_query: EmbedFunction,
    search_vectors: SearchFunction,
) -> list[QuestionProbe]:
    probes: list[QuestionProbe] = []
    for row in rows:
        query_vector = await embed_query(row["question"])
        matches = await search_vectors(
            query_vector=query_vector,
            top_k=TOP_K,
            similarity_threshold=UNFILTERED_THRESHOLD,
        )
        scored = sorted(
            (
                (float(match["similarity"]), _matches_expected_section(match, row["expected_sections"]))
                for match in matches
            ),
            key=lambda item: item[0],
            reverse=True,
        )
        probes.append(
            QuestionProbe(
                answerable=row["answerable"],
                out_of_scope_reason=row.get("out_of_scope_reason"),
                matches=tuple(scored),
            )
        )
    return probes


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def metrics_at_threshold(probes: Sequence[QuestionProbe], threshold: float) -> ThresholdMetrics:
    """Tính metric cho một ngưỡng. Danh sách matches đã sắp giảm dần nên lọc theo ngưỡng chính là lấy tiền tố."""
    answerable = [probe for probe in probes if probe.answerable]
    out_of_scope = [probe for probe in probes if not probe.answerable]

    def visible(probe: QuestionProbe) -> list[bool]:
        return [relevant for similarity, relevant in probe.matches if similarity >= threshold]

    hits = sum(any(visible(probe)) for probe in answerable)
    false_refusals = sum(not visible(probe) for probe in answerable)

    group_rates: dict[str, float | None] = {}
    for reason, _ in OUT_OF_SCOPE_GROUPS:
        group = [probe for probe in out_of_scope if probe.out_of_scope_reason == reason]
        refusals = sum(not visible(probe) for probe in group)
        group_rates[reason] = _rate(refusals, len(group))

    total_refusals = sum(not visible(probe) for probe in out_of_scope)
    return ThresholdMetrics(
        threshold=threshold,
        hit_at_3=hits / len(answerable),
        false_refusal_rate=false_refusals / len(answerable),
        group_refusal_rates=group_rates,
        total_refusal_rate=_rate(total_refusals, len(out_of_scope)),
    )


def build_thresholds(minimum: float, maximum: float, step: float) -> list[float]:
    count = math.floor((maximum - minimum) / step + 1e-9) + 1
    return [round(minimum + index * step, 4) for index in range(count)]


def recommend_threshold(metrics: Sequence[ThresholdMetrics]) -> ThresholdMetrics | None:
    """Ngưỡng cao nhất mà Từ chối nhầm = 0%. Từ chối nhầm không giảm khi ngưỡng tăng nên lấy phần tử cuối đạt điều kiện."""
    valid = [item for item in metrics if item.false_refusal_rate == 0.0]
    return max(valid, key=lambda item: item.threshold) if valid else None


def _format_percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def print_sweep_table(metrics: Sequence[ThresholdMetrics]) -> None:
    labels = (
        "Threshold",
        "Hit@3 (answerable)",
        "Từ chối nhầm % (answerable)",
        "Từ chối đúng - Ngoài miền %",
        "Từ chối đúng - Thiếu dữ liệu/nhà thờ %",
        "Từ chối đúng - Tổng ngoài phạm vi %",
    )
    rows = [
        (
            f"{item.threshold:.2f}",
            _format_percent(item.hit_at_3),
            _format_percent(item.false_refusal_rate),
            _format_percent(item.group_refusal_rates["outside_domain"]),
            _format_percent(item.group_refusal_rates["missing_church"]),
            _format_percent(item.total_refusal_rate),
        )
        for item in metrics
    ]
    widths = [max(len(labels[i]), *(len(row[i]) for row in rows)) for i in range(len(labels))]
    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    print(border)
    print("| " + " | ".join(label.ljust(widths[i]) for i, label in enumerate(labels)) + " |")
    print(border)
    for row in rows:
        print("| " + " | ".join(value.ljust(widths[i]) for i, value in enumerate(row)) + " |")
    print(border)


def _validate_range(parser: argparse.ArgumentParser, minimum: float, maximum: float, step: float) -> None:
    values = (minimum, maximum, step)
    if not all(math.isfinite(value) for value in values):
        parser.error("--min, --max, --step phải là số hữu hạn.")
    if not -1 <= minimum <= maximum <= 1:
        parser.error("Cần -1 <= --min <= --max <= 1.")
    if step <= 0:
        parser.error("--step phải lớn hơn 0.")


async def _run_probes(rows: Sequence[dict[str, Any]], database: str | None) -> tuple[list[QuestionProbe], str, str]:
    configure_local_database(database)

    from app.core.config import settings
    from app.db.pgvector_store import close_db_pool, search_similar_vectors
    from app.services.embedding import embed_queries

    try:
        probes = await probe_questions(rows, embed_queries, search_similar_vectors)
    finally:
        await close_db_pool()
    return probes, settings.EMBEDDING_MODEL, settings.POSTGRES_DB


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Quét ngưỡng cosine similarity để chọn retrieval.similarity_threshold trên tập dev."
    )
    parser.add_argument(
        "--split",
        choices=("dev", "test"),
        default="dev",
        help="Mặc định dev. Không dùng test để tuning; truyền test sẽ in cảnh báo rò rỉ dữ liệu.",
    )
    parser.add_argument("--min", dest="minimum", type=float, default=0.50, help="Ngưỡng nhỏ nhất (mặc định 0.50).")
    parser.add_argument("--max", dest="maximum", type=float, default=0.85, help="Ngưỡng lớn nhất (mặc định 0.85).")
    parser.add_argument("--step", type=float, default=0.02, help="Bước quét (mặc định 0.02).")
    parser.add_argument(
        "--database",
        help="Tên PostgreSQL database trên localhost (mặc định lấy từ cấu hình .env).",
    )
    args = parser.parse_args()
    _validate_range(parser, args.minimum, args.maximum, args.step)

    if args.split == "test":
        print(
            "CẢNH BÁO: đang quét trên tập TEST (hold-out). Chọn ngưỡng trên test làm rò rỉ dữ liệu kiểm thử; "
            "chỉ dùng tập test để đánh giá cuối cùng.",
            file=sys.stderr,
        )

    from app.core.config import settings

    domain_profile = settings.DOMAIN_PROFILE
    dataset = load_dataset(_dataset_path(args.split, domain_profile))
    probes, embedding_model, database = asyncio.run(_run_probes(dataset, args.database))

    thresholds = build_thresholds(args.minimum, args.maximum, args.step)
    metrics = [metrics_at_threshold(probes, threshold) for threshold in thresholds]

    print(f"Domain: {domain_profile} | Tập: {args.split} ({len(dataset)} câu) | Database: {database}")
    print(f"Model embedding: {embedding_model} | top_k: {TOP_K}")
    print(f"Dải quét: {thresholds[0]:.2f} -> {thresholds[-1]:.2f}, bước {args.step:.2f}\n")
    print_sweep_table(metrics)

    best = recommend_threshold(metrics)
    if best is None:
        print(
            "\nKhông có ngưỡng nào trong dải quét đạt Từ chối nhầm = 0%. "
            "Hãy giảm --min để quét dải thấp hơn."
        )
    else:
        print(
            f"\nĐề xuất retrieval.similarity_threshold = {best.threshold:.2f} "
            f"(cao nhất với Từ chối nhầm = 0.0% trên tập {args.split}; "
            f"Hit@3 = {_format_percent(best.hit_at_3)}, "
            f"Từ chối đúng tổng = {_format_percent(best.total_refusal_rate)})."
        )


if __name__ == "__main__":
    main()
