from pathlib import Path

import pytest

from app.core.config import settings
from app.domain import schema_factory
from app.domain.registry import clear_profile_cache
from scripts import ingest_pdfs
from scripts.ingest_pdfs import FileIngestResult, build_ingest_targets, summarize_domain

DOMAIN_ROOT = Path(__file__).resolve().parents[1] / "config" / "domains"
AVAILABLE = ["default", "liturgy", "medical"]


@pytest.fixture
def repo_domains(monkeypatch):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(DOMAIN_ROOT))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    clear_profile_cache()
    schema_factory.clear_model_caches()
    yield
    clear_profile_cache()
    schema_factory.clear_model_caches()


def test_domain_only_uses_profile_source_dir(repo_domains, tmp_path):
    targets = build_ingest_targets(
        domain="medical",
        source_dir=None,
        run_all=False,
        available_domains=AVAILABLE,
        raw_root=tmp_path,
    )

    assert [(t.domain, t.source_dir) for t in targets] == [
        ("medical", ingest_pdfs.PROJECT_ROOT / "data" / "raw_pdfs" / "medical")
    ]


def test_domain_is_inferred_from_source_folder_name(tmp_path):
    source = tmp_path / "liturgy"
    source.mkdir()

    targets = build_ingest_targets(
        domain=None,
        source_dir=source,
        run_all=False,
        available_domains=AVAILABLE,
        raw_root=tmp_path,
    )

    assert targets[0].domain == "liturgy"
    assert targets[0].source_dir == source


def test_missing_domain_and_source_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="--domain"):
        build_ingest_targets(
            domain=None,
            source_dir=None,
            run_all=False,
            available_domains=AVAILABLE,
            raw_root=tmp_path,
        )


def test_unknown_inferred_domain_is_rejected(tmp_path):
    source = tmp_path / "khong_co_profile"
    source.mkdir()

    with pytest.raises(ValueError, match="Miền không hợp lệ"):
        build_ingest_targets(
            domain=None,
            source_dir=source,
            run_all=False,
            available_domains=AVAILABLE,
            raw_root=tmp_path,
        )


def test_all_runs_every_folder_that_has_a_profile(tmp_path, capsys):
    for name in ("medical", "liturgy", "stray"):
        (tmp_path / name).mkdir()

    targets = build_ingest_targets(
        domain=None,
        source_dir=None,
        run_all=True,
        available_domains=AVAILABLE,
        raw_root=tmp_path,
    )

    assert [t.domain for t in targets] == ["liturgy", "medical"]
    assert "Bỏ qua stray" in capsys.readouterr().out


def test_all_cannot_be_combined_with_domain(tmp_path):
    with pytest.raises(ValueError, match="--all"):
        build_ingest_targets(
            domain="medical",
            source_dir=None,
            run_all=True,
            available_domains=AVAILABLE,
            raw_root=tmp_path,
        )


def test_summary_counts_files_failures_and_chunks():
    results = [
        FileIngestResult(name="a.pdf", status="success", chunks=5, inserted=5),
        FileIngestResult(name="b.pdf", status="failed", error="timeout"),
        FileIngestResult(name="c.pdf", status="success", chunks=3, inserted=3),
    ]

    summary = summarize_domain("medical", results)

    assert (summary.files, summary.succeeded, summary.failed) == (3, 2, 1)
    assert (summary.chunks, summary.vectors) == (8, 8)
