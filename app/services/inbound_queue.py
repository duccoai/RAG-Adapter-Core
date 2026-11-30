import json
from datetime import datetime

from app.channels.base import ChannelAdapter, InboundMessage
from app.core.config import settings
from app.db.redis_cache import get_redis

_ENQUEUE_IF_NEW_SCRIPT = """
if redis.call("EXISTS", KEYS[1]) == 1 then
    return false
end
local entry_id = redis.call("XADD", KEYS[2], "*", "payload", ARGV[2])
redis.call("SET", KEYS[1], "1", "EX", ARGV[1])
return entry_id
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
    entry_id = await get_redis().eval(
        _ENQUEUE_IF_NEW_SCRIPT,
        2,
        dedup_key,
        inbound_stream_key(),
        adapter.dedup_ttl_seconds,
        payload,
    )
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
