import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.config import settings
from app.core.security import ZALO_SIGNATURE_HEADER, verify_zalo_signature
from app.schemas.zalo import ZaloWebhookEvent
from app.services import zalo_service


@dataclass(frozen=True)
class InboundMessage:
    sender_id: str
    msg_id: str
    text: str | None


class ZaloAdapter:
    name = "zalo"

    def __init__(self) -> None:
        self.max_message_chars = settings.ZALO_REPLY_MAX_CHARS
        self.dedup_ttl_seconds = settings.ZALO_EVENT_DEDUP_TTL_SECONDS

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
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

    def parse_update(self, update: Mapping[str, Any] | ZaloWebhookEvent) -> InboundMessage | None:
        if isinstance(update, ZaloWebhookEvent):
            payload = update.model_dump()
        elif isinstance(update, Mapping):
            payload = update
        else:
            return None

        if payload.get("event_name") != "user_send_text":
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
            sender_id=sender_id,
            msg_id=msg_id,
            text=text if isinstance(text, str) else None,
        )

    async def send_text(self, user_id: str, text: str) -> None:
        await zalo_service.send_text(user_id, text)