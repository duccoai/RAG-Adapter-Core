from collections.abc import Mapping
from datetime import datetime, timezone

from pydantic import ValidationError

from app.channels.base import InboundMessage
from app.channels.formatting import strip_markdown_emphasis
from app.channels.telegram import client
from app.channels.telegram.schemas import TelegramUpdate
from app.channels.telegram.security import TELEGRAM_SECRET_HEADER, verify_telegram_secret


class TelegramAdapter:
    name = "telegram"

    def __init__(self) -> None:
        from app.core.config import settings

        self.max_message_chars = settings.TELEGRAM_REPLY_MAX_CHARS
        self.dedup_ttl_seconds = settings.TELEGRAM_EVENT_DEDUP_TTL_SECONDS

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        from app.core.config import settings

        expected = settings.TELEGRAM_WEBHOOK_SECRET
        if expected is None:
            return False

        # Header HTTP không phân biệt hoa thường, nên so khớp không phân biệt hoa thường
        provided = next(
            (
                value
                for key, value in headers.items()
                if key.lower() == TELEGRAM_SECRET_HEADER.lower()
            ),
            None,
        )
        return verify_telegram_secret(
            provided_secret=provided,
            expected_secret=expected.get_secret_value(),
        )

    def parse_update(self, raw_body: bytes) -> InboundMessage | None:
        try:
            update = TelegramUpdate.model_validate_json(raw_body)
        except ValidationError:
            return None

        message = update.message
        # Chỉ nhận tin nhắn riêng tư từ người dùng thật, bỏ qua chat nhóm và tin từ bot
        if message is None or message.from_user is None or message.from_user.is_bot:
            return None
        if message.chat.type != "private":
            return None

        text = message.text
        return InboundMessage(
            channel=self.name,
            sender_id=str(message.chat.id),
            message_id=str(update.update_id),
            # Sticker, ảnh... không có text nên giữ None để dispatcher trả HINT_TEXT
            text=text if text else None,
            received_at=datetime.fromtimestamp(message.date, tz=timezone.utc),
        )

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        deadline: float | None = None,
    ) -> None:
        await client.send_message(
            recipient_id,
            strip_markdown_emphasis(text),
            deadline=deadline,
        )
