from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domain.profile import DomainProfile
    from app.schemas.answer import AnswerBase

# Thứ tự ưu tiên khi cắt: đoạn văn -> dòng -> khoảng trắng -> ký tự
_SPLIT_SEPARATORS = ("\n\n", "\n", " ")


def strip_markdown_emphasis(text: str) -> str:
    """Remove bold markers and heading prefixes for plain-text channels."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    return re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)


def get_profile() -> DomainProfile:
    from app.domain.profile import get_profile as load_profile

    return load_profile()


def split_text(text: str, limit: int) -> list[str]:
    """Chia theo đoạn văn, rồi theo dòng, rồi theo ký tự khi một đoạn vẫn quá dài."""
    if limit < 1:
        raise ValueError("limit phải lớn hơn 0")
    text = text.strip()
    if not text:
        return []
    return _split_recursive(text, limit, _SPLIT_SEPARATORS)


def _split_recursive(text: str, limit: int, separators: tuple[str, ...]) -> list[str]:
    if len(text) <= limit:
        return [text]
    if not separators:
        # Không còn dấu phân tách nào: cắt cứng theo số ký tự
        return [text[i : i + limit] for i in range(0, len(text), limit)]

    separator, remaining = separators[0], separators[1:]
    if separator not in text:
        return _split_recursive(text, limit, remaining)

    chunks: list[str] = []
    current = ""
    for piece in (p.strip() for p in text.split(separator)):
        if not piece:
            continue
        if len(piece) > limit:
            # Đoạn quá dài: xả phần đang gom rồi cắt đệ quy với dấu phân tách nhỏ hơn
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_recursive(piece, limit, remaining))
            continue

        candidate = f"{current}{separator}{piece}" if current else piece
        if len(candidate) <= limit:
            current = candidate
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


def _build_sections(result: AnswerBase) -> list[str]:
    from app.domain.schema_factory import get_disclaimer

    profile = get_profile()
    labels = profile.labels
    sections = [result.answer.strip()]

    unique_notices = list(
        dict.fromkeys(
            notice.strip()
            for notice in getattr(result, "notices", [])
            if notice and notice.strip()
        )
    )
    sections.extend(unique_notices)

    for item in profile.channel_fields:
        value = getattr(result, item.field, None)
        if value is None:
            continue
        rendered_value = str(value).strip()
        if rendered_value:
            sections.append(f"{item.label} {rendered_value}")

    # Chỉ lấy nguồn đã được kiểm chứng, bỏ trùng và bỏ mục rỗng, giữ thứ tự
    unique_sources = list(dict.fromkeys(s.strip() for s in result.sources if s and s.strip()))
    if unique_sources:
        source_lines = [f"- {source}" for source in unique_sources]
        citation = profile.citation
        is_no_context = result.answer.strip() == profile.messages.no_context.strip()
        if (
            not is_no_context
            and citation.document_label
            and citation.document_label.strip()
            and citation.document_url
            and citation.document_url.strip()
        ):
            source_lines.append(
                f"- {citation.document_label}: {citation.document_url}"
            )
        sections.append(labels.sources + "\n" + "\n".join(source_lines))

    disclaimer = get_disclaimer()
    if disclaimer:
        sections.append(disclaimer)
    return sections


def result_to_text(result: AnswerBase) -> str:
    """Ghép answer, các trường bổ sung, nguồn và disclaimer thành một văn bản."""
    return "\n\n".join(_build_sections(result))