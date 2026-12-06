import logging
from types import SimpleNamespace

import pymupdf
import pytest

from app.domain.profile import IngestConfig
from app.services import ingestion
from app.services.ingestion import (
    chunk_markdown,
    clean_markdown_text,
    extract_and_chunk_pdf,
    validate_heading_pattern,
)


def test_clean_markdown_text_removes_running_lines_and_page_numbers():
    lines = []
    for i in range(6):
        lines += ["Tài liệu nhà thuốc", f"Nội dung đoạn số {i}.", f"Trang {i + 1}"]
    cleaned = clean_markdown_text("\n".join(lines))

    assert "Tài liệu nhà thuốc" not in cleaned
    assert "Trang 1" not in cleaned
    assert "Nội dung đoạn số 0." in cleaned


def test_chunk_markdown_splits_h4_sections_and_cleans_repeated_table_header(
    monkeypatch,
):
    monkeypatch.setattr(
        ingestion,
        "get_profile",
        lambda: SimpleNamespace(ingest=IngestConfig(header_levels=4)),
    )
    table_header = "|**Tên thuốc**|**Liều dùng**|"
    table_separator = "|---|---|"
    markdown = (
        "# Hướng dẫn\n"
        "## Điều trị\n"
        "### Thuốc\n"
        "#### Liều thấp\n"
        f"{table_header}\n"
        f"{table_separator}\n"
        "|Thuốc A|1 viên|\n"
        f"{table_header}\n"
        f"{table_separator}\n"
        "|Thuốc B|2 viên|\n\n"
        "#### Liều cao\n"
        f"{table_header}\n"
        f"{table_separator}\n"
        "|Thuốc C|3 viên|"
    )

    cleaned = clean_markdown_text(markdown)
    chunks = chunk_markdown(cleaned, source="guide.pdf")

    assert cleaned.count(table_header) == 2
    assert cleaned.count(table_separator) == 2
    assert [chunk["metadata"]["headers"]["h4"] for chunk in chunks] == [
        "Liều thấp",
        "Liều cao",
    ]
    assert "Thuốc A" in chunks[0]["content"]
    assert "Thuốc B" in chunks[0]["content"]
    assert "Thuốc C" in chunks[1]["content"]


def test_chunk_markdown_inherits_headers_and_builds_breadcrumb():
    long_body = "Đoạn văn dài. " * 200
    markdown = (
        "# Chương 1\n"
        "Giới thiệu ngắn.\n\n"
        "## Mục A\n"
        f"{long_body}\n\n"
        "### Mục A.1\n"
        "Nội dung ngắn."
    )

    chunks = chunk_markdown(markdown, source="demo.pdf", chunk_size=600, chunk_overlap=100)

    assert len(chunks) > 2
    assert [c["metadata"]["chunk_index"] for c in chunks] == list(range(len(chunks)))
    assert all(c["metadata"]["source"] == "demo.pdf" for c in chunks)

    # Các sub-chunk của Mục A phải kế thừa đủ headers từ tầng 1
    mục_a_chunks = [
        c for c in chunks
        if c["metadata"]["headers"].get("h2") == "Mục A" and "h3" not in c["metadata"]["headers"]
    ]
    assert len(mục_a_chunks) >= 2
    assert all(c["metadata"]["headers"]["h1"] == "Chương 1" for c in mục_a_chunks)
    assert all(c["content"].startswith("Tiêu đề: Chương 1 > Mục A\nNội dung: ") for c in mục_a_chunks)

    last = chunks[-1]
    assert last["content"] == "Tiêu đề: Chương 1 > Mục A > Mục A.1\nNội dung: Nội dung ngắn."


def test_heading_pattern_warns_for_malformed_liturgy_h4_and_strict_rejects(caplog):
    markdown = "#### Vấp.1 Nhà thờ Hạnh Thông Tây"
    pattern = r"^(?:\d+\.\d+\.\d+ Cụm .+|Nhà thờ .+)$"

    with caplog.at_level(logging.WARNING, logger=ingestion.__name__):
        mismatches = validate_heading_pattern(
            markdown,
            source="liturgy.pdf",
            heading_pattern=pattern,
        )

    assert mismatches == ["Vấp.1 Nhà thờ Hạnh Thông Tây"]
    assert "Vấp.1 Nhà thờ Hạnh Thông Tây" in caplog.text
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    with pytest.raises(ingestion.HeadingPatternMismatchError, match="Vấp.1"):
        validate_heading_pattern(
            markdown,
            source="liturgy.pdf",
            heading_pattern=pattern,
            strict=True,
        )


def test_extract_promotes_bold_church_title_to_h4(tmp_path, monkeypatch):
    pdf_path = tmp_path / "liturgy.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    markdown = (
        "### 3.2 Khu vực Quận 3\n\n"
        "**_Nhà thờ Kỳ Đồng (Đức Mẹ Hằng Cứu Giúp)_**\n\n"
        "Giờ lễ Chúa Nhật: 05:00."
    )
    monkeypatch.setattr(ingestion, "pdf_to_markdown", lambda _: markdown)
    monkeypatch.setattr(
        ingestion,
        "get_profile",
        lambda: SimpleNamespace(
            ingest=IngestConfig(
                header_levels=4,
                heading_pattern=r"^(?:\d+\.\d+\.\d+ Cụm .+|Nhà thờ .+)$",
            )
        ),
    )

    chunks = extract_and_chunk_pdf(pdf_path)

    assert chunks[0]["metadata"]["headers"]["h4"] == (
        "Nhà thờ Kỳ Đồng (Đức Mẹ Hằng Cứu Giúp)"
    )


@pytest.mark.parametrize(
    "heading",
    ["Nhà thờ Hạnh Thông Tây", "3.10.1 Cụm Thủ Đức (Thủ Đức cũ)"],
)
def test_heading_pattern_accepts_standard_liturgy_h4(heading):
    pattern = r"^(?:\d+\.\d+\.\d+ Cụm .+|Nhà thờ .+)$"

    assert validate_heading_pattern(
        f"#### {heading}",
        source="liturgy.pdf",
        heading_pattern=pattern,
    ) == []


@pytest.fixture
def sample_pdf(tmp_path):
    pdf_path = tmp_path / "Triệu-chứng-bệnh-ở-nhà-thuốc.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Sample medical document for ingestion testing.")
    document.save(pdf_path)
    document.close()
    return pdf_path


def test_extract_and_chunk_pdf(sample_pdf):
    chunks = extract_and_chunk_pdf(sample_pdf)

    assert len(chunks) > 0
    assert all(c["content"].startswith(("Tiêu đề: ", "Nội dung: ")) for c in chunks)
    assert all(c["metadata"]["source"] == "Triệu-chứng-bệnh-ở-nhà-thuốc.pdf" for c in chunks)
    assert [c["metadata"]["chunk_index"] for c in chunks] == list(range(len(chunks)))

# === THÊM ĐOẠN PRINT NÀY ĐỂ XEM KẾT QUẢ TRỰC QUAN ===
    print(f"\n👉 Tổng số chunks trích xuất được từ PDF thực tế: {len(chunks)}")
    if len(chunks) > 50:
        print(f"\n🔍 Mẫu chunk 50:\n{chunks[100]}")
    else:
        print(f"\n🔍 Mẫu chunk cuối:\n{chunks[-1]}")