import hashlib
import json
import logging

from app.core.config import settings
from app.db.redis_cache import get_redis

logger = logging.getLogger(__name__)

_APPEND_TURN_ONCE_SCRIPT = """
local key_type = redis.call("TYPE", KEYS[1]).ok
if key_type ~= "none" and key_type ~= "list" then
    return redis.error_reply("memory key is not a list")
end
if redis.call("SET", KEYS[2], "1", "NX", "EX", ARGV[4]) then
    local pushed = redis.pcall("RPUSH", KEYS[1], ARGV[1], ARGV[2])
    if type(pushed) == "table" and pushed.err then
        redis.call("DEL", KEYS[2])
        return pushed
    end
    redis.call("LTRIM", KEYS[1], -tonumber(ARGV[3]), -1)
    redis.call("EXPIRE", KEYS[1], ARGV[5])
    return 1
end
return 0
"""


def _memory_key(user_id: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}:memory:{user_id}"


def _clip(text: str) -> str:
    limit = settings.REDIS_MEMORY_MAX_CHARS
    return text if len(text) <= limit else text[:limit] + "..."


async def load_history(user_id: str) -> list[dict[str, str]]:
    """Trả về lịch sử theo thứ tự cũ -> mới. Lỗi Redis trả về danh sách rỗng."""
    try:
        raw_items = await get_redis().lrange(_memory_key(user_id), 0, -1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không đọc được memory (user_id=%s): %s", user_id, exc)
        return []
    return [json.loads(item) for item in raw_items]


async def append_turn(user_id: str, question: str, answer: str) -> None:
    """Ghi một lượt hỏi-đáp, giữ tối đa REDIS_MEMORY_MAX_TURNS lượt, làm mới TTL."""
    key = _memory_key(user_id)
    max_items = settings.REDIS_MEMORY_MAX_TURNS * 2  # mỗi lượt là 2 phần tử
    turns = [
        json.dumps({"role": "user", "content": _clip(question)}, ensure_ascii=False),
        json.dumps({"role": "assistant", "content": _clip(answer)}, ensure_ascii=False),
    ]
    try:
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.rpush(key, *turns)
            pipe.ltrim(key, -max_items, -1)
            pipe.expire(key, settings.REDIS_MEMORY_TTL_SECONDS)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không ghi được memory (user_id=%s): %s", user_id, exc)


async def append_turn_once(
    user_id: str,
    question: str,
    answer: str,
    message_id: str,
) -> bool:
    """Append one inbound turn idempotently; unlike append_turn, Redis failures propagate."""
    digest = hashlib.sha256(f"{user_id}\0{message_id}".encode("utf-8")).hexdigest()
    marker_key = f"{settings.REDIS_KEY_PREFIX}:memory:inbound:{digest}"
    max_items = settings.REDIS_MEMORY_MAX_TURNS * 2
    turns = [
        json.dumps(
            {"role": "user", "content": _clip(question)},
            ensure_ascii=False,
        ),
        json.dumps(
            {"role": "assistant", "content": _clip(answer)},
            ensure_ascii=False,
        ),
    ]
    return bool(
        await get_redis().eval(
            _APPEND_TURN_ONCE_SCRIPT,
            2,
            _memory_key(user_id),
            marker_key,
            turns[0],
            turns[1],
            max_items,
            settings.INBOUND_JOB_STATE_TTL_SECONDS,
            settings.REDIS_MEMORY_TTL_SECONDS,
        )
    )


async def clear_history(user_id: str) -> None:
    """Xóa hội thoại của một user (dùng cho endpoint reset ở bước 7)."""
    await get_redis().delete(_memory_key(user_id))
