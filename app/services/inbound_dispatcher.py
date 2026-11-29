import logging

from app.channels.base import ChannelAdapter, InboundMessage
from app.channels.formatting import result_to_text, split_text
from app.channels.messages import FALLBACK_TEXT, HINT_TEXT
from app.channels.registry import get_adapter
from app.core.config import settings
from app.db.redis_cache import get_redis
from app.services.chat_memory_service import answer_with_memory

logger = logging.getLogger(__name__)

TEXT_MIN_CHARS = 2
TEXT_MAX_CHARS = 1000


async def claim_inbound(message: InboundMessage, adapter: ChannelAdapter) -> bool:
    """Claim message_id for this channel; Redis failures are fail-open."""
    key = f"{settings.REDIS_KEY_PREFIX}:channel:{adapter.name}:event:{message.message_id}"
    try:
        claimed = await get_redis().set(
            key,
            "1",
            nx=True,
            ex=adapter.dedup_ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - handle the message if Redis is unavailable
        logger.warning(
            "Không kiểm tra được message_id=%s trên channel=%s, xử lý như tin mới: %s",
            message.message_id,
            adapter.name,
            exc,
        )
        return True
    return bool(claimed)


def _memory_user_id(message: InboundMessage) -> str:
    """Keep Zalo's historical user_id; namespace other channels to avoid collisions."""
    if message.channel == "zalo":
        return message.sender_id
    return f"{message.channel}:{message.sender_id}"


async def handle_inbound(message: InboundMessage) -> None:
    adapter = get_adapter(message.channel)
    if not await claim_inbound(message, adapter):
        logger.info(
            "Bỏ qua tin nhắn trùng message_id=%s trên channel=%s",
            message.message_id,
            message.channel,
        )
        return

    text = (message.text or "").strip()
    if not (TEXT_MIN_CHARS <= len(text) <= TEXT_MAX_CHARS):
        await _safe_send(adapter, message.sender_id, HINT_TEXT)
        return

    memory_user_id = _memory_user_id(message)
    try:
        result = await answer_with_memory(user_id=memory_user_id, message=text)
        chunks = split_text(result_to_text(result), limit=adapter.max_message_chars)
    except Exception:  # noqa: BLE001 - don't drop background message handling
        logger.exception(
            "Lỗi xử lý RAG cho channel=%s, user_id=%s",
            message.channel,
            memory_user_id,
        )
        chunks = [FALLBACK_TEXT]

    for chunk in chunks:
        await _safe_send(adapter, message.sender_id, chunk)


async def _safe_send(adapter: ChannelAdapter, recipient_id: str, text: str) -> None:
    try:
        await adapter.send_text(recipient_id, text)
    except Exception:  # noqa: BLE001
        logger.exception(
            "Không gửi được tin channel=%s cho recipient_id=%s",
            adapter.name,
            recipient_id,
        )