import json
import logging
from datetime import datetime

from app.channels.base import ChannelAdapter, InboundMessage
from app.core.exceptions import AppBaseException
from app.core.config import settings
from app.db.redis_cache import get_redis

logger = logging.getLogger(__name__)

_ENQUEUE_IF_NEW_SCRIPT = """
if redis.call("SET", KEYS[1], "1", "NX", "EX", ARGV[1]) then
    local entry_id = redis.pcall(
        "XADD", KEYS[2], "MAXLEN", "~", ARGV[3], "*", "data", ARGV[2]
    )
    if type(entry_id) == "table" and entry_id.err then
        redis.call("DEL", KEYS[1])
        return entry_id
    end
    return entry_id
end
return 0
"""


def inbound_stream_key() -> str:
    return f"{settings.REDIS_KEY_PREFIX}:inbound:stream"


def inbound_consumer_group() -> str:
    return f"{settings.REDIS_KEY_PREFIX}:inbound:workers"


async def enqueue_if_new(
    message: InboundMessage,
    adapter: ChannelAdapter,
) -> bool:
    dedup_key = (
        f"{settings.REDIS_KEY_PREFIX}:channel:{adapter.name}:"
        f"event:{message.message_id}"
    )
    payload = json.dumps(
        {
            "channel": message.channel,
            "sender_id": message.sender_id,
            "message_id": message.message_id,
            "text": message.text,
            "received_at": message.received_at.isoformat(),
        },
        ensure_ascii=False,
    )
    try:
        entry_id = await get_redis().eval(
            _ENQUEUE_IF_NEW_SCRIPT,
            2,
            dedup_key,
            inbound_stream_key(),
            adapter.dedup_ttl_seconds,
            payload,
            settings.INBOUND_STREAM_MAXLEN,
        )
    except Exception as exc:
        logger.error("Không thể ghi inbound vào Redis Stream: %s", type(exc).__name__)
        raise AppBaseException(
            "Hàng đợi hiện không khả dụng, vui lòng gửi lại sau.",
            status_code=503,
            retryable=True,
        ) from exc
    return bool(entry_id)


def deserialize_inbound(payload: str) -> InboundMessage:
    data = json.loads(payload)
    return InboundMessage(
        channel=data["channel"],
        sender_id=data["sender_id"],
        message_id=data["message_id"],
        text=data["text"],
        received_at=datetime.fromisoformat(data["received_at"]),
    )
