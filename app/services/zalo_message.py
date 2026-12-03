from app.channels.formatting import result_to_text, split_text
from app.channels.messages import FALLBACK_TEXT, HINT_TEXT
from app.schemas.answer import AnswerBase


def format_zalo_reply(result: AnswerBase, limit: int) -> list[str]:
    """Ghép answer, trường cấu hình kênh, nguồn và disclaimer thành các tin <= limit ký tự.

    Thứ tự: answer -> channel_fields -> sources -> disclaimer.
    sources chỉ lấy từ result.sources đã được kiểm chứng.
    """
    return split_text(result_to_text(result), limit)
