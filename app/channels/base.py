# app/channels/base.py
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Protocol


@dataclass(frozen=True)
class InboundMessage:
    channel: str            # "zalo" | "telegram"
    sender_id: str          # Zalo: user_id; Telegram: chat.id (dạng chuỗi)
    message_id: str         # Dùng cho dedup; Telegram: update_id
    text: str | None
    received_at: datetime


class ChannelAdapter(Protocol):
    name: str               # Khóa định danh kênh, dùng làm tiền tố Redis
    max_message_chars: int  # Giới hạn một tin gửi đi của nền tảng
    dedup_ttl_seconds: int  # Thời gian nhớ message_id để chống trả lời trùng

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool: ...

    def parse_update(self, raw_body: bytes) -> InboundMessage | None:
        """Trả None nếu không phải tin nhắn từ người dùng (cập nhật trạng thái, tin từ bot, chat nhóm).
        Tin không có text (ảnh, sticker) vẫn trả InboundMessage với text=None."""
        ...

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        deadline: float | None = None,
    ) -> None: ...
