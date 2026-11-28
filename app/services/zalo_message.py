from app.schemas.medical import MedicalResponseSchema

FALLBACK_TEXT = "Hệ thống đang bận, bạn vui lòng thử lại sau ít phút."
HINT_TEXT = "Vui lòng nhập câu hỏi có ít nhất 2 ký tự và không quá 1000 ký tự."

DOSAGE_LABEL = "Liều khuyến nghị:"
SOURCES_LABEL = "Nguồn tham khảo:"
# Thứ tự ưu tiên khi cắt: đoạn văn -> dòng -> khoảng trắng -> ký tự
_SPLIT_SEPARATORS = ("\n\n", "\n", " ")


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


def _build_sections(result: MedicalResponseSchema) -> list[str]:
    sections = [result.answer.strip()]

    if result.recommended_dosage and result.recommended_dosage.strip():
        sections.append(f"{DOSAGE_LABEL} {result.recommended_dosage.strip()}")

    # Chỉ lấy nguồn đã được kiểm chứng, bỏ trùng và bỏ mục rỗng, giữ thứ tự
    unique_sources = list(dict.fromkeys(s.strip() for s in result.sources if s and s.strip()))
    if unique_sources:
        sections.append(SOURCES_LABEL + "\n" + "\n".join(f"- {s}" for s in unique_sources))

    if result.disclaimer and result.disclaimer.strip():
        sections.append(result.disclaimer.strip())
    return sections


def format_zalo_reply(result: MedicalResponseSchema, limit: int) -> list[str]:
    """Ghép answer, liều khuyến nghị, nguồn và disclaimer thành các tin <= limit ký tự.

    Thứ tự: answer -> recommended_dosage (nếu có) -> sources (nếu có) -> disclaimer.
    sources chỉ lấy từ result.sources đã được kiểm chứng.
    """
    full_text = "\n\n".join(_build_sections(result))
    return split_text(full_text, limit)
