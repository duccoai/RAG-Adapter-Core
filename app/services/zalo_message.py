from app.channels.formatting import (
    DOSAGE_LABEL,
    SOURCES_LABEL,
    result_to_text,
    split_text,
)
from app.channels.messages import FALLBACK_TEXT, HINT_TEXT
from app.schemas.medical import MedicalResponseSchema


def format_zalo_reply(result: MedicalResponseSchema, limit: int) -> list[str]:
    """Ghép answer, liều khuyến nghị, nguồn và disclaimer thành các tin <= limit ký tự.

    Thứ tự: answer -> recommended_dosage (nếu có) -> sources (nếu có) -> disclaimer.
    sources chỉ lấy từ result.sources đã được kiểm chứng.
    """
    return split_text(result_to_text(result), limit)
