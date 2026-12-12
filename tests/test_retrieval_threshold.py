import asyncio
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from pydantic import ValidationError

from app.core.config import settings
from app.domain import profile as profile_module
from app.domain.profile import RetrievalConfig, get_profile
from app.schemas.answer import AnswerBase
from app.services import chat_memory_service, rag_engine
from scripts import evaluate
from scripts import sweep_threshold as sweep

REAL_DOMAIN_ROOT = Path(__file__).resolve().parents[1] / "config" / "domains"


def _build_domain_root(tmp_path: Path, thresholds: dict[str, float]) -> Path:
    """Sao chép profile thật rồi đặt ngưỡng riêng cho từng miền để kiểm tra việc đổi profile."""
    root = tmp_path / "domains"
    shutil.copytree(REAL_DOMAIN_ROOT.parent / "defaults", tmp_path / "defaults")
    for name, threshold in thresholds.items():
        target_dir = root / name
        shutil.copytree(REAL_DOMAIN_ROOT / name, target_dir)
        profile_path = target_dir / "profile.yaml"
        data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
        data["retrieval"] = {"similarity_threshold": threshold}
        profile_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return root


@pytest.fixture
def domain_root(tmp_path, monkeypatch):
    root = _build_domain_root(tmp_path, {"medical": 0.61, "liturgy": 0.47})
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(root))
    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", None)
    profile_module.get_profile.cache_clear()
    yield root
    profile_module.get_profile.cache_clear()


def _use_profile(monkeypatch, name: str) -> None:
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", name)
    profile_module.get_profile.cache_clear()


# ---------- 1. Validate cấu hình ngưỡng trong DomainProfile ----------


def test_retrieval_config_defaults_to_half():
    assert RetrievalConfig().similarity_threshold == 0.50


@pytest.mark.parametrize("value", [0.0, 0.5, 1.0])
def test_retrieval_config_accepts_bounds_inclusive(value):
    assert RetrievalConfig(similarity_threshold=value).similarity_threshold == value


@pytest.mark.parametrize("value", [-0.01, -1.0, 1.01])
def test_retrieval_config_rejects_out_of_range(value):
    with pytest.raises(ValidationError):
        RetrievalConfig(similarity_threshold=value)


@pytest.mark.parametrize("value", [-0.1, 1.2])
def test_get_profile_rejects_invalid_threshold_from_yaml(tmp_path, monkeypatch, value):
    root = _build_domain_root(tmp_path, {"medical": value})
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(root))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "medical")
    profile_module.get_profile.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_profile()
    finally:
        profile_module.get_profile.cache_clear()


@pytest.mark.parametrize(
    ("name", "expected_threshold"),
    [("medical", 0.68), ("liturgy", 0.64), ("_example", 0.50)],
)
def test_real_profiles_declare_initial_threshold(monkeypatch, name, expected_threshold):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(REAL_DOMAIN_ROOT))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", name)
    profile_module.get_profile.cache_clear()
    try:
        assert get_profile().retrieval.similarity_threshold == expected_threshold
    finally:
        profile_module.get_profile.cache_clear()


# ---------- 2. Đổi ngưỡng theo DOMAIN_PROFILE ----------


def test_resolve_threshold_priority(domain_root, monkeypatch):
    _use_profile(monkeypatch, "medical")

    assert rag_engine.resolve_similarity_threshold() == 0.61
    assert rag_engine.resolve_similarity_threshold(0.9) == 0.9

    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", 0.33)
    assert rag_engine.resolve_similarity_threshold() == 0.33
    assert rag_engine.resolve_similarity_threshold(0.9) == 0.9


@pytest.fixture
def captured_retrieval(monkeypatch):
    captured: list[float] = []

    async def fake_embed(text):
        return [0.1]

    async def fake_search(*, query_vector, top_k, similarity_threshold, category_filter=None):
        captured.append(similarity_threshold)
        return []

    monkeypatch.setattr(rag_engine, "embed_queries", fake_embed)
    monkeypatch.setattr(rag_engine, "search_similar_vectors", fake_search)
    return captured


def test_retrieve_contexts_follows_domain_profile_switch(domain_root, monkeypatch, captured_retrieval):
    async def run_once():
        return await rag_engine.retrieve_contexts(query="câu hỏi")

    _use_profile(monkeypatch, "medical")
    asyncio.run(run_once())
    _use_profile(monkeypatch, "liturgy")
    asyncio.run(run_once())
    _use_profile(monkeypatch, "medical")
    asyncio.run(run_once())

    assert captured_retrieval == [0.61, 0.47, 0.61]


def test_answer_with_memory_uses_active_profile_threshold_when_omitted(
    domain_root,
    monkeypatch,
    captured_retrieval,
):
    monkeypatch.setattr(
        chat_memory_service,
        "load_history",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        chat_memory_service,
        "_get_cached",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(chat_memory_service, "_set_cached", AsyncMock())
    monkeypatch.setattr(chat_memory_service, "append_turn", AsyncMock())
    monkeypatch.setattr(rag_engine, "get_answer_model", lambda: AnswerBase)

    for profile_name in ("medical", "liturgy"):
        _use_profile(monkeypatch, profile_name)
        asyncio.run(
            chat_memory_service.answer_with_memory(
                user_id="same-user",
                message="question",
                persist_history=False,
            )
        )

    assert captured_retrieval == [0.61, 0.47]


def test_retrieve_contexts_explicit_threshold_overrides_profile(domain_root, monkeypatch, captured_retrieval):
    _use_profile(monkeypatch, "liturgy")

    asyncio.run(rag_engine.retrieve_contexts(query="q", similarity_threshold=0.8))

    assert captured_retrieval == [0.8]


def test_retrieve_contexts_env_threshold_overrides_profile(domain_root, monkeypatch, captured_retrieval):
    _use_profile(monkeypatch, "liturgy")
    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", 0.33)

    asyncio.run(rag_engine.retrieve_contexts(query="q"))

    assert captured_retrieval == [0.33]


@pytest.fixture
def evaluate_capture(monkeypatch):
    captured: dict = {}

    async def fake_run_local(rows, threshold, database):
        captured["threshold"] = threshold
        results = [
            {
                "answerable": True,
                "has_context": True,
                "first_relevant_rank": 1,
                "latency_ms": 1.0,
                "question_type": "direct",
                "out_of_scope_reason": None,
            },
            {
                "answerable": False,
                "has_context": False,
                "first_relevant_rank": None,
                "latency_ms": 1.0,
                "question_type": "out_of_scope",
                "out_of_scope_reason": "outside_domain",
            },
        ]
        return results, "embedding-model", "test_db"

    rows = [
        {"question": "q1", "answerable": True, "expected_sections": ["Mục A"]},
        {"question": "q2", "answerable": False, "expected_sections": []},
    ]
    monkeypatch.setattr(evaluate, "_run_local_evaluation", fake_run_local)
    monkeypatch.setattr(evaluate, "load_dataset", lambda path: rows)
    monkeypatch.setattr(evaluate, "_git_commit", lambda: "abc1234")
    return captured


def test_evaluate_uses_profile_threshold_when_flag_missing(domain_root, monkeypatch, evaluate_capture, capsys):
    monkeypatch.setattr(sys, "argv", ["evaluate.py", "--split", "dev"])

    _use_profile(monkeypatch, "medical")
    evaluate.main()
    _use_profile(monkeypatch, "liturgy")
    evaluate.main()

    assert evaluate_capture["threshold"] == 0.47
    assert "0.470" in capsys.readouterr().out


def test_evaluate_explicit_flag_overrides_profile(domain_root, monkeypatch, evaluate_capture):
    monkeypatch.setattr(sys, "argv", ["evaluate.py", "--split", "dev", "--threshold", "0.7"])
    _use_profile(monkeypatch, "medical")

    evaluate.main()

    assert evaluate_capture["threshold"] == 0.7


def test_evaluate_rejects_out_of_range_flag(domain_root, monkeypatch, evaluate_capture):
    monkeypatch.setattr(sys, "argv", ["evaluate.py", "--threshold", "1.5"])
    _use_profile(monkeypatch, "medical")

    with pytest.raises(SystemExit):
        evaluate.main()
    assert "threshold" not in evaluate_capture


# ---------- 3. Logic quét ngưỡng của sweep_threshold (mock, không gọi API) ----------


def _sample_probes():
    P = sweep.QuestionProbe
    return [
        P(True, None, ((0.9, True), (0.6, False))),
        P(True, None, ((0.7, True),)),
        P(True, None, ((0.55, True),)),
        P(False, "outside_domain", ((0.62, False), (0.4, False))),
        P(False, "outside_domain", ((0.3, False),)),
        P(False, "missing_church", ((0.8, False),)),
    ]


def test_probe_questions_embeds_once_and_searches_unfiltered(monkeypatch):
    rows = [
        {"question": "q1", "answerable": True, "expected_sections": ["Mục A"]},
        {"question": "q2", "answerable": False, "expected_sections": [], "out_of_scope_reason": "outside_domain"},
    ]
    embed_calls: list[str] = []
    search_calls: list[dict] = []

    async def fake_embed(text):
        embed_calls.append(text)
        return [1.0] if text == "q1" else [2.0]

    async def fake_search(*, query_vector, top_k, similarity_threshold):
        search_calls.append({"top_k": top_k, "threshold": similarity_threshold})
        if query_vector == [1.0]:
            return [
                {"similarity": 0.6, "metadata": {"headers": {"h1": "Mục khác"}}},
                {"similarity": 0.9, "metadata": {"headers": {"h1": "Mục A"}}},
            ]
        return []

    probes = asyncio.run(sweep.probe_questions(rows, fake_embed, fake_search))

    assert embed_calls == ["q1", "q2"]
    assert len(search_calls) == 2
    assert all(call == {"top_k": sweep.TOP_K, "threshold": sweep.UNFILTERED_THRESHOLD} for call in search_calls)
    assert probes[0].matches == ((0.9, True), (0.6, False))
    assert probes[1].matches == ()
    assert probes[1].out_of_scope_reason == "outside_domain"


def test_metrics_at_threshold_counts_refusals_and_hits():
    low = sweep.metrics_at_threshold(_sample_probes(), 0.50)
    assert low.hit_at_3 == 1.0
    assert low.false_refusal_rate == 0.0
    assert low.group_refusal_rates == {"outside_domain": 0.5, "missing_church": 0.0}
    assert low.total_refusal_rate == pytest.approx(1 / 3)

    high = sweep.metrics_at_threshold(_sample_probes(), 0.56)
    assert high.hit_at_3 == pytest.approx(2 / 3)
    assert high.false_refusal_rate == pytest.approx(1 / 3)


def test_metrics_at_margin_groups_notice_rates_by_expected_scope():
    P = sweep.QuestionProbe
    probes = [
        P(True, None, ((0.90, True), (0.86, False)), "lookup"),
        P(True, None, ((0.90, True), (0.70, False)), "listing"),
        P(True, None, ((0.90, True), (0.88, False)), "count"),
        P(False, "outside_domain", ((0.90, False), (0.89, False)), "count"),
    ]

    metrics = sweep.metrics_at_margin(
        probes,
        threshold=0.5,
        top_k=2,
        margin=0.05,
    )

    assert metrics.sample_counts == {"lookup": 1, "listing": 1, "count": 1}
    assert metrics.notice_counts == {"lookup": 1, "listing": 0, "count": 1}
    assert metrics.notice_rates == {"lookup": 1.0, "listing": 0.0, "count": 1.0}


def test_recommend_margin_chooses_largest_margin_meeting_all_rates():
    def metric(margin, lookup, listing, count):
        return sweep.ScopeNoticeMetrics(
            margin=margin,
            sample_counts={"lookup": 8, "listing": 8, "count": 8},
            notice_counts={"lookup": 0, "listing": 6, "count": 7},
            notice_rates={"lookup": lookup, "listing": listing, "count": count},
        )

    metrics = [
        metric(0.02, 0.0, 0.75, 0.875),
        metric(0.05, 0.125, 0.875, 0.875),
        metric(0.08, 0.25, 1.0, 1.0),
    ]

    recommended = sweep.recommend_margin(metrics)

    assert recommended is metrics[1]


def test_build_thresholds_covers_range_with_step():
    thresholds = sweep.build_thresholds(0.50, 0.85, 0.02)

    assert thresholds[0] == 0.50
    assert thresholds[-1] == 0.84
    assert len(thresholds) == 18
    assert len(sweep.build_thresholds(0.5, 0.85, 0.05)) == 8


def test_recommend_threshold_returns_highest_zero_false_refusal():
    metrics = [sweep.metrics_at_threshold(_sample_probes(), t) for t in sweep.build_thresholds(0.5, 0.6, 0.02)]

    best = sweep.recommend_threshold(metrics)

    assert best is not None
    assert best.threshold == 0.54
    assert best.false_refusal_rate == 0.0


def test_recommend_threshold_none_when_every_threshold_refuses_answerable():
    P = sweep.QuestionProbe
    probes = [P(True, None, ((0.3, True),))]
    metrics = [sweep.metrics_at_threshold(probes, t) for t in sweep.build_thresholds(0.5, 0.6, 0.05)]

    assert sweep.recommend_threshold(metrics) is None


def test_probe_questions_then_metrics_end_to_end(monkeypatch):
    rows = [{"question": "q", "answerable": True, "expected_sections": ["Mục A"]}]

    async def fake_embed(text):
        return [1.0]

    async def fake_search(*, query_vector, top_k, similarity_threshold):
        return [{"similarity": 0.66, "metadata": {"headers": {"h2": "Mục A"}}}]

    probes = asyncio.run(sweep.probe_questions(rows, fake_embed, fake_search))
    metrics = sweep.metrics_at_threshold(probes, 0.65)

    assert metrics.hit_at_3 == 1.0
    assert metrics.false_refusal_rate == 0.0


@pytest.fixture
def sweep_run(monkeypatch):
    captured: dict = {}

    async def fake_run_probes(rows, database):
        captured["called"] = True
        return _sample_probes(), "embedding-model", "test_db"

    monkeypatch.setattr(sweep, "_run_probes", fake_run_probes)
    monkeypatch.setattr(sweep, "load_dataset", lambda path: [{"question": "q", "answerable": True, "expected_sections": ["A"]}])
    return captured


def test_sweep_main_defaults_to_dev_without_warning(domain_root, monkeypatch, sweep_run, capsys):
    _use_profile(monkeypatch, "medical")
    monkeypatch.setattr(sys, "argv", ["sweep_threshold.py", "--min", "0.5", "--max", "0.6", "--step", "0.02"])

    sweep.main()
    captured = capsys.readouterr()

    assert "CẢNH BÁO" not in captured.err
    assert "Đề xuất retrieval.similarity_threshold = 0.54" in captured.out
    assert "| 0.56" in captured.out


def test_sweep_main_warns_when_split_is_test(domain_root, monkeypatch, sweep_run, capsys):
    _use_profile(monkeypatch, "medical")
    monkeypatch.setattr(sys, "argv", ["sweep_threshold.py", "--split", "test", "--min", "0.5", "--max", "0.6"])

    sweep.main()

    assert "CẢNH BÁO" in capsys.readouterr().err


def test_sweep_main_rejects_non_positive_step(domain_root, monkeypatch, sweep_run):
    _use_profile(monkeypatch, "medical")
    monkeypatch.setattr(sys, "argv", ["sweep_threshold.py", "--step", "0"])

    with pytest.raises(SystemExit):
        sweep.main()


def test_sweep_main_margin_sweep_uses_profile_scope_top_k(
    domain_root, monkeypatch, sweep_run, capsys
):
    _use_profile(monkeypatch, "liturgy")
    rows = [
        {
            "question": "q",
            "answerable": True,
            "expected_sections": ["A"],
            "expected_scope": "lookup",
        }
    ]
    monkeypatch.setattr(sweep, "load_dataset", lambda _path: rows)

    async def fake_run_probes(rows, database, top_k):
        sweep_run["top_k"] = top_k
        return [
            sweep.QuestionProbe(
                True,
                None,
                ((0.8, True), (0.79, True)),
                "lookup",
            )
        ], "embedding-model", "test_db"

    monkeypatch.setattr(sweep, "_run_probes", fake_run_probes)
    monkeypatch.setattr(sys, "argv", ["sweep_threshold.py", "--margin-sweep"])

    sweep.main()
    output = capsys.readouterr().out

    assert sweep_run["top_k"] == 5
    assert "0.02" in output and "0.10" in output
    assert "lookup <=12.5%" in output
