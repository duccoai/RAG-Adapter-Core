import csv
import logging
import re
import unicodedata
from collections import Counter
from pathlib import Path

import pymupdf4llm
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

from app.core.exceptions import AppBaseException
from app.domain.profile import get_profile

logger = logging.getLogger(__name__)


def _header_configuration() -> tuple[list[tuple[str, str]], list[str]]:
    header_levels = get_profile().ingest.header_levels
    HEADERS_TO_SPLIT_ON = [
        ("#" * level, f"h{level}") for level in range(1, header_levels + 1)
    ]
    HEADER_KEYS = [key for _, key in HEADERS_TO_SPLIT_ON]
    return HEADERS_TO_SPLIT_ON, HEADER_KEYS

# Dòng không phải tiêu đề, ngắn, lặp lại từ REPEAT_THRESHOLD lần trở lên được coi là header/footer chạy trang
REPEAT_THRESHOLD = 5
REPEAT_MAX_LENGTH = 80

# Số trang đứng riêng một dòng: "12", "- 12 -", "Trang 12", "12/120", "Trang 12/120"
PAGE_NUMBER_PATTERN = re.compile(
    r"^[\-–—\s]*(?:trang\s*)?\d{1,4}(?:\s*/\s*\d{1,4})?[\-–—\s]*$",
    re.IGNORECASE,
)
HEADING_PATTERN = re.compile(r"^#{1,6}\s")
EMPHASIS_PATTERN = re.compile(r"[*_`]+")
BLANK_LINES_PATTERN = re.compile(r"\n{3,}")
LEADING_PUNCTUATION_PATTERN = re.compile(r"^[\.\,\;\:\s]+")
TABLE_HEADER_CELL_PATTERN = re.compile(r"\*\*.+\*\*")
TABLE_SEPARATOR_CELL_PATTERN = re.compile(r":?-{3,}:?")
H4_HEADING_PATTERN = re.compile(r"^####[ \t]+(.+?)[ \t]*$", re.MULTILINE)
BOLD_CHURCH_TITLE_PATTERN = re.compile(r"^[ \t]*\*\*_([^*\n].*?)_\*\*[ \t]*$")


class HeadingPatternMismatchError(ValueError):
    """Raised when strict ingestion finds an h4 title outside the configured format."""


class SourceTitleMismatchError(ValueError):
    """Raised when a verified source title is not present in the PDF headings."""


def _normalize_title_key(title: str) -> str:
    return " ".join(unicodedata.normalize("NFC", title).casefold().split())


def load_source_urls(pdf_path: str | Path) -> dict[str, str]:
    """Load verified title-to-URL mappings from the PDF's optional companion CSV."""
    csv_path = Path(pdf_path).with_suffix(".sources.csv")
    if not csv_path.exists():
        return {}

    with csv_path.open(encoding="utf-8-sig", newline="") as sources_file:
        reader = csv.DictReader(sources_file)
        fieldnames = set(reader.fieldnames or [])
        url_column = "source_url" if "source_url" in fieldnames else "url"
        required_columns = {"title", "verified_at", url_column}
        missing_columns = required_columns.difference(fieldnames)
        if missing_columns:
            missing = ", ".join(sorted(missing_columns))
            raise ValueError(
                f"Source CSV {csv_path} is missing required column(s): {missing}"
            )

        source_urls: dict[str, str] = {}
        for line_number, row in enumerate(reader, start=2):
            if not (row.get("verified_at") or "").strip():
                continue

            title = _clean_header_text(row.get("title") or "")
            url = (row.get(url_column) or "").strip()
            if not title or not url:
                raise ValueError(
                    f"Verified source row {line_number} in {csv_path} "
                    "must include a title and URL"
                )

            title_key = _normalize_title_key(title)
            if title_key in source_urls:
                raise ValueError(
                    f"Duplicate verified source title in {csv_path}: {title!r}"
                )
            source_urls[title_key] = url

    return source_urls


def _attach_source_urls(
    chunks: list[dict],
    source_urls: dict[str, str],
    source_name: str,
) -> list[dict]:
    matched_titles: set[str] = set()
    missing_churches: set[str] = set()

    for chunk in chunks:
        headers = chunk["metadata"].get("headers")
        if not isinstance(headers, dict):
            continue

        headings = [
            (int(match.group(1)), title)
            for key, title in headers.items()
            if isinstance(title, str)
            and title
            and (match := re.fullmatch(r"h(\d+)", key))
        ]
        if not headings:
            continue

        _, deepest_title = max(headings, key=lambda heading: heading[0])
        title_key = _normalize_title_key(deepest_title)
        source_url = source_urls.get(title_key)
        if source_url:
            chunk["metadata"]["source_url"] = source_url
            matched_titles.add(title_key)
        elif "nhà thờ" in deepest_title.casefold():
            missing_churches.add(deepest_title)

    unmatched_titles = set(source_urls).difference(matched_titles)
    if unmatched_titles:
        titles = ", ".join(sorted(unmatched_titles))
        raise SourceTitleMismatchError(
            f"Verified source title(s) in {source_name}.sources.csv "
            f"do not match PDF headings: {titles}"
        )

    for title in sorted(missing_churches):
        logger.warning(
            "Church heading in %s has no verified source URL: %r",
            source_name,
            title,
        )

    return chunks


def _promote_bold_church_titles(markdown: str) -> str:
    lines = markdown.splitlines()
    for index, line in enumerate(lines):
        match = BOLD_CHURCH_TITLE_PATTERN.fullmatch(line)
        if match is None:
            continue
        title = _clean_header_text(match.group(1))
        if "nhà thờ" in title.casefold():
            lines[index] = f"#### {title}"
    return "\n".join(lines)


def validate_heading_pattern(
    markdown: str,
    source: str,
    heading_pattern: str,
    strict: bool = False,
) -> list[str]:
    matcher = re.compile(heading_pattern)
    mismatches = [
        _clean_header_text(title)
        for title in H4_HEADING_PATTERN.findall(markdown)
        if not matcher.fullmatch(_clean_header_text(title))
    ]
    if not mismatches:
        return []

    if strict:
        titles = ", ".join(repr(title) for title in mismatches)
        raise HeadingPatternMismatchError(
            f"h4 title(s) in {source} do not match ingest.heading_pattern "
            f"{heading_pattern!r}: {titles}"
        )

    for title in mismatches:
        logger.warning(
            "h4 title in %s does not match ingest.heading_pattern %r: %r",
            source,
            heading_pattern,
            title,
        )
    return mismatches


def _table_cells(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return []
    return [cell.strip() for cell in stripped[1:-1].split("|")]


def _is_bold_table_header(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(
        TABLE_HEADER_CELL_PATTERN.fullmatch(cell) for cell in cells
    )


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(
        TABLE_SEPARATOR_CELL_PATTERN.fullmatch(cell) for cell in cells
    )


def _is_table_data_row(line: str) -> bool:
    cells = _table_cells(line)
    return (
        bool(cells)
        and any(cells)
        and not _is_bold_table_header(line)
        and not _is_table_separator(line)
    )

# định nghĩa hàm nhận diện dòng heading Markdown, use HEADING_PATTERN
# (Bỏ qua tiêu đề (không cho vào diện xóa rác lặp lại) và giữ nguyên dấu # để Tầng 1 còn biết đường chia mục)
def _is_repeat_candidate(line: str) -> bool:
    """Dòng văn bản thường (không phải heading, bảng) đủ ngắn để có thể là header/footer"""
    stripped = line.strip()
    return (
        bool(stripped)
        and not HEADING_PATTERN.match(stripped)
        and not stripped.startswith("|")
        and len(stripped) <= REPEAT_MAX_LENGTH
    )

# định nghĩa hàm làm sạch markdown (after read and converter pdf -> markdown)
# (Sau khi Tầng 1 tách mục xong, lôi title ra gọt dấu *, _, ` và khoảng thừa before lưu metadata và gắn Breadcrumb)
def clean_markdown_text(markdown: str) -> str:
    """Lọc nhẹ Markdown: bỏ header/footer lặp lại và số trang đứng riêng, giữ nguyên tiêu đề và nội dung"""
    # Chuẩn hoá ký tự "ƣ/Ƣ" (lỗi mã hoá của PDF) thành "ư/Ư"
    markdown = markdown.replace("ƣ", "ư").replace("Ƣ", "Ư")
    lines = [line.rstrip() for line in markdown.splitlines()]

    # Đếm số lần xuất hiện của từng dòng ứng viên header/footer (so khớp theo chữ thường, bỏ khoảng trắng thừa)
    candidate_counts = Counter(
        " ".join(line.split()).lower() for line in lines if _is_repeat_candidate(line)
    )
    repeated_lines = {
        text for text, count in candidate_counts.items() if count >= REPEAT_THRESHOLD
    }

    kept_lines: list[str] = []
    skip_table_separator = False
    previous_nonempty_line = ""
    for index, line in enumerate(lines):
        if skip_table_separator:
            skip_table_separator = False
            continue

        stripped = line.strip()
        if PAGE_NUMBER_PATTERN.match(stripped): # bắt các số trang từ pdf thành MD đang đứng riêng để xóa nó tránh nhiễu content, vector..
            continue
        if _is_repeat_candidate(line) and " ".join(stripped.split()).lower() in repeated_lines:
            continue
        if (
            _is_bold_table_header(line)
            and index + 1 < len(lines)
            and _is_table_separator(lines[index + 1])
            and _is_table_data_row(previous_nonempty_line)
        ):
            skip_table_separator = True
            continue
        kept_lines.append(line)
        if stripped:
            previous_nonempty_line = line

    cleaned = "\n".join(kept_lines)
    return BLANK_LINES_PATTERN.sub("\n\n", cleaned).strip()

# hàm chuyển toàn bộ pdf thành chuỗi markdown
def pdf_to_markdown(pdf_path: Path) -> str:
    """Chuyển toàn bộ PDF thành một chuỗi Markdown liền mạch, không tách theo trang"""
    try:
        return pymupdf4llm.to_markdown(str(pdf_path))
    except Exception as ex:
        raise AppBaseException(
            message=f"Không thể đọc nội dung file PDF: {ex}",
            status_code=422,
        ) from ex

# hàm làm sạch title khi đã 
def _clean_header_text(text: str) -> str:
    """Bỏ ký tự định dạng Markdown (*, _, `) còn sót trong tên tiêu đề"""
    return " ".join(EMPHASIS_PATTERN.sub("", text).split())


# 2 hàm dưới là setup và gắn breadcrumb vào content mỗi chunk
def _build_breadcrumb(headers: dict[str, str], header_keys: list[str]) -> str:
    """Nối chuỗi phân cấp tiêu đề: 'Header 1 > Header 2 > Header 3'"""
    return " > ".join(headers[key] for key in header_keys if headers.get(key))


def _with_breadcrumb(
    headers: dict[str, str],
    body: str,
    header_keys: list[str],
) -> str:
    """Gắn breadcrumb vào đầu nội dung chunk để ngữ cảnh tiêu đề đi cùng văn bản khi embedding"""
    breadcrumb = _build_breadcrumb(headers, header_keys)
    if not breadcrumb:
        return f"Nội dung: {body}"
    return f"Tiêu đề: {breadcrumb}\nNội dung: {body}"


def chunk_markdown(
    markdown: str,
    source: str,
    chunk_size: int = 600,
    chunk_overlap: int = 100,
) -> list[dict]:
    """Băm Markdown hai tầng: theo tiêu đề (tầng 1), rồi đệ quy theo độ dài (tầng 2)"""
    HEADERS_TO_SPLIT_ON, HEADER_KEYS = _header_configuration()
    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=HEADERS_TO_SPLIT_ON,
        strip_headers=True,
    )
    body_splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    chunks: list[dict] = []
    chunk_index = 0

    # TẦNG 1: mỗi section có một bộ headers (h1/h2/h3) đúng với vị trí của nó trong tài liệu
    for section in header_splitter.split_text(markdown):
        section_headers = {
            key: _clean_header_text(value)
            for key, value in section.metadata.items()
            if key in HEADER_KEYS and value
        }

        # TẦNG 2: băm đệ quy phần vượt giới hạn; mọi sub-chunk đều được merge lại metadata/headers của section cha
        for body in body_splitter.split_text(section.page_content):
            body = LEADING_PUNCTUATION_PATTERN.sub("", body).strip()
            if not body:
                continue

            chunks.append(
                {
                    "content": _with_breadcrumb(section_headers, body, HEADER_KEYS),
                    "metadata": {
                        "source": source,                   # Tên file PDF nguồn
                        "chunk_index": chunk_index,         # Thứ tự toàn cục của chunk trong tài liệu
                        "headers": dict(section_headers),   # Headers kế thừa từ tầng 1 (h1/h2/h3)
                    },
                }
            )
            chunk_index += 1

    return chunks


def extract_and_chunk_pdf(
    pdf_path: str | Path,
    chunk_size: int = 600,       # Kích thước tối đa mỗi đoạn văn bản (mặc định 600 ký tự)
    chunk_overlap: int = 100,    # Số ký tự chồng lấp giữa các chunk liền kề (mặc định 100)
    strict: bool = False,
) -> list[dict]:
    """Đọc PDF thành Markdown liền mạch, làm sạch, băm 2 tầng và trả về danh sách chunk kèm metadata"""

    # 1. KIỂM TRA TÍNH HỢP LỆ CỦA FILE
    file_path = Path(pdf_path)
    if not file_path.exists() or file_path.suffix.lower() != ".pdf":
        raise AppBaseException(
            message=f"Không tìm thấy file PDF hợp lệ tại: {file_path}",
            status_code=400,
        )

    # 2. PDF -> MARKDOWN TOÀN CỤC (một chuỗi duy nhất, giữ header xuyên suốt các trang)
    markdown = pdf_to_markdown(file_path)

    # 3. LÀM SẠCH NHẸ TRƯỚC KHI BĂM
    cleaned_markdown = clean_markdown_text(markdown)
    source_urls = load_source_urls(file_path)
    if not cleaned_markdown:
        return _attach_source_urls([], source_urls, file_path.name)

    heading_pattern = get_profile().ingest.heading_pattern
    if heading_pattern is not None:
        cleaned_markdown = _promote_bold_church_titles(cleaned_markdown)
        validate_heading_pattern(
            cleaned_markdown,
            source=file_path.name,
            heading_pattern=heading_pattern,
            strict=strict,
        )

    # 4. BĂM HAI TẦNG + GẮN BREADCRUMB + METADATA
    chunks = chunk_markdown(
        cleaned_markdown,
        source=file_path.name,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    return _attach_source_urls(chunks, source_urls, file_path.name)
