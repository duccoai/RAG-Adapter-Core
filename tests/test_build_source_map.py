import csv
from pathlib import Path

from app.core.config import settings
from app.domain import profile as profile_module
from app.services.ingestion import load_source_urls
from scripts import build_source_map


def test_source_csv_matches_all_43_liturgy_church_headings(monkeypatch):
    repo_root = Path(__file__).resolve().parents[1]
    pdf_path = (
        repo_root
        / "data"
        / "raw_pdfs"
        / "liturgy"
        / "tra_cuu_phung_vu_tphcm.pdf"
    )
    csv_path = pdf_path.with_suffix(".sources.csv")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "liturgy")
    monkeypatch.setattr(
        settings,
        "DOMAIN_PROFILE_DIR",
        str(repo_root / "config" / "domains"),
    )
    profile_module.get_profile.cache_clear()
    try:
        sections = build_source_map.extract_church_sections(pdf_path)
    finally:
        profile_module.get_profile.cache_clear()

    with csv_path.open(encoding="utf-8-sig", newline="") as source_file:
        rows = list(csv.DictReader(source_file))

    heading_titles = {title for title, _ in sections}
    csv_titles = {row["title"] for row in rows}
    assert len(heading_titles) == len(csv_titles) == len(rows) == 43
    assert csv_titles == heading_titles
    assert len(load_source_urls(pdf_path)) == 43
    assert all(
        row["status"] == "verified" and row["verified_at"] and row["url"]
        for row in rows
    )


def test_comparison_key_normalizes_site_title_and_pdf_heading():
    assert build_source_map._comparison_key(
        "Nhà thờ Kỳ Đồng (Đức Mẹ Hằng Cứu Giúp)"
    ) == build_source_map._comparison_key(
        "Giờ lễ Nhà Thờ Kỳ Đồng – Giờ lễ"
    )


def test_build_source_map_marks_candidates_for_review_and_preserves_verification(
    tmp_path, monkeypatch
):
    pdf_path = tmp_path / "churches.pdf"
    output_path = tmp_path / "churches.sources.csv"
    monkeypatch.setattr(
        build_source_map,
        "extract_church_sections",
        lambda _: [("Nhà thờ A", []), ("Nhà thờ Missing", [])],
    )
    output_path.write_text(
        "title,url,verified_at,status,matched_title\n"
        "Nhà thờ A,https://giothanhle.net/gio-le/a/,2026-12-06,verified,Nhà thờ A\n",
        encoding="utf-8",
    )
    listings = [
        {"title": "Giờ lễ Nhà Thờ Missing - Giờ lễ", "url": "https://giothanhle.net/gio-le/missing/"}
    ]

    rows = build_source_map.build_source_map(pdf_path, output_path, listings)

    assert [row["status"] for row in rows] == ["verified", "review"]
    assert rows[0]["verified_at"] == "2026-12-06"
    assert rows[1]["url"] == "https://giothanhle.net/gio-le/missing/"
    with output_path.open(encoding="utf-8-sig", newline="") as source_file:
        assert len(list(csv.DictReader(source_file))) == 2


def test_build_source_map_marks_unmatched_title_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build_source_map,
        "extract_church_sections",
        lambda _: [("Nhà thờ Missing", [])],
    )

    rows = build_source_map.build_source_map(
        tmp_path / "churches.pdf",
        tmp_path / "churches.sources.csv",
        listings=[],
    )

    assert rows == [
        {
            "title": "Nhà thờ Missing",
            "url": "",
            "verified_at": "",
            "status": "missing",
            "matched_title": "",
        }
    ]


def test_build_source_map_prefers_pdf_embedded_source_url(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build_source_map,
        "extract_church_sections",
        lambda _: [
            ("Nhà thờ A", ["https://giothanhle.net/gio-le/nha-tho-a/"])
        ],
    )
    listings = [
        {
            "title": "Nhà Thờ A",
            "url": "https://giothanhle.net/gio-le/nha-tho-a/",
        }
    ]

    rows = build_source_map.build_source_map(
        tmp_path / "churches.pdf",
        tmp_path / "churches.sources.csv",
        listings,
    )

    assert rows[0]["url"] == listings[0]["url"]
    assert rows[0]["matched_title"] == "Nhà Thờ A"
    assert rows[0]["status"] == "review"
