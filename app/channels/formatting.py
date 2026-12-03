from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domain.profile import DomainProfile
    from app.schemas.answer import AnswerBase

# Thứ tự ưu tiên khi cắt: đoạn văn -> dòng -> khoảng trắng -> ký tự
_SPLIT_SEPARATORS = ("\n\n", "\n", " ")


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
    labels = get_profile().labels
    sections = [result.answer.strip()]

    recommended_dosage = getattr(result, "recommended_dosage", None)
    if (
        labels.dosage
        and isinstance(recommended_dosage, str)
        and recommended_dosage.strip()
    ):
        sections.append(f"{labels.dosage} {recommended_dosage.strip()}")

    # Chỉ lấy nguồn đã được kiểm chứng, bỏ trùng và bỏ mục rỗng, giữ thứ tự
    unique_sources = list(dict.fromkeys(s.strip() for s in result.sources if s and s.strip()))
    if unique_sources:
        sections.append(labels.sources + "\n" + "\n".join(f"- {s}" for s in unique_sources))

    disclaimer = getattr(result, "disclaimer", None)
    if isinstance(disclaimer, str):
        if disclaimer.strip():
            sections.append(disclaimer.strip())
    else:
        notices = getattr(result, "notices", [])
        if isinstance(notices, list):
            sections.extend(
                notice.strip()
                for notice in notices
                if isinstance(notice, str) and notice.strip()
            )
    return sections


def result_to_text(result: AnswerBase) -> str:
    """Ghép answer, liều khuyến nghị, nguồn và disclaimer thành một văn bản."""
    return "\n\n".join(_build_sections(result))