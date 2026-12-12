import json
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.channels.base import InboundMessage
from app.channels.formatting import strip_markdown_emphasis
from app.channels.zalo import client
from app.channels.zalo.security import ZALO_SIGNATURE_HEADER, verify_zalo_signature


class ZaloAdapter:
    name = "zalo"

    def __init__(self) -> None:
        from app.core.config import settings

        self.max_message_chars = settings.ZALO_REPLY_MAX_CHARS
        self.dedup_ttl_seconds = settings.ZALO_EVENT_DEDUP_TTL_SECONDS

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        from app.core.config import settings

        secret = settings.ZALO_OA_SECRET_KEY
        if secret is None:
            return False

        try:
            payload = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return False
        if not isinstance(payload, Mapping):
            return False

        signature = next(
            (
                value
                for key, value in headers.items()
                if key.lower() == ZALO_SIGNATURE_HEADER.lower()
            ),
            None,
        )
        return verify_zalo_signature(
            raw_body=raw_body,
            signature_header=signature,
            app_id=str(payload.get("app_id") or ""),
            timestamp=payload.get("timestamp") or "",
            oa_secret_key=secret.get_secret_value(),
            max_age_seconds=settings.ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS,
        )

    def parse_update(self, raw_body: bytes) -> InboundMessage | None:
        try:
            payload: Any = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(payload, Mapping) or payload.get("event_name") != "user_send_text":
            return None

        sender = payload.get("sender")
        message = payload.get("message")
        if not isinstance(sender, Mapping) or not isinstance(message, Mapping):
            return None

        sender_id = sender.get("id")
        msg_id = message.get("msg_id")
        if not isinstance(sender_id, str) or not sender_id:
            return None
        if not isinstance(msg_id, str) or not msg_id:
            return None

        text = message.get("text")
        return InboundMessage(
            channel=self.name,
            sender_id=sender_id,
            message_id=msg_id,
            text=text if isinstance(text, str) and text else None,
            received_at=datetime.now(timezone.utc),
        )

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        deadline: float | None = None,
    ) -> None:
        await client.send_text(
            recipient_id,
            strip_markdown_emphasis(text),
            deadline=deadline,
        )
