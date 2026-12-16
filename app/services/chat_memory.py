import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.db.chat_history_store import delete_chat_turns, load_context_window
from app.db.redis_cache import get_redis
from app.domain.profile import get_profile

logger = logging.getLogger(__name__)

_RESTORE_HISTORY_IF_EMPTY_SCRIPT = """
if redis.call("EXISTS", KEYS[1]) == 0 then
    for i = 2, #ARGV do
        redis.call("RPUSH", KEYS[1], ARGV[i])
    end
    if #ARGV > 1 then
        redis.call("EXPIRE", KEYS[1], ARGV[1])
    end
end
return redis.call("LRANGE", KEYS[1], 0, -1)
"""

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


def _key(user_id: str) -> str:
    return f"{get_profile().name}:{user_id}"


def _memory_key(user_id: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}:chat_ctx:v4:{_key(user_id)}"


def _clip(text: str) -> str:
    limit = settings.REDIS_MEMORY_MAX_CHARS
    return text if len(text) <= limit else text[:limit] + "..."


def _turn_messages(
    question: str,
    answer: str,
    focus: str | None,
    created_at: datetime | None = None,
) -> list[str]:
    """Serialize một lượt hỏi-đáp; trường focus chỉ được ghi khi có giá trị."""
    timestamp = (created_at or datetime.now(timezone.utc)).isoformat()
    assistant: dict[str, str] = {"role": "assistant", "content": _clip(answer)}
    assistant["created_at"] = timestamp
    if focus:
        assistant["focus"] = focus
    return [
        json.dumps(
            {"role": "user", "content": _clip(question), "created_at": timestamp},
            ensure_ascii=False,
        ),
        json.dumps(assistant, ensure_ascii=False),
    ]


def _context_identity(user_id: str) -> tuple[str, str]:
    channel, separator, chat_id = user_id.partition(":")
    if separator and channel in {"http", "telegram"}:
        return channel, chat_id
    return "zalo", user_id


def _is_within_window(message: dict[str, str], cutoff: datetime) -> bool:
    value = message.get("created_at")
    if not isinstance(value, str) or not value:
        return False
    try:
        created_at = datetime.fromisoformat(value)
    except ValueError:
        return False
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at >= cutoff


def _limit_context(history: list[dict[str, str]]) -> list[dict[str, str]]:
    return history[-(settings.CONTEXT_MAX_TURNS * 2):]


async def load_history(
    user_id: str,
    *,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    """Load lịch sử cũ -> mới trong cửa sổ TTL, dùng PostgreSQL khi Redis miss."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=settings.CONTEXT_WINDOW_MINUTES)
    try:
        raw_items = await get_redis().lrange(_memory_key(user_id), 0, -1)
        redis_history = [
            message
            for message in (json.loads(item) for item in raw_items)
            if _is_within_window(message, cutoff)
        ]
        redis_history = _limit_context(redis_history)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không đọc được memory (user_id=%s): %s", user_id, exc)
        raw_items = []
        redis_history = []

    if redis_history:
        logger.info(
            "context: turns=%d window_min=%d source=%s",
            len(redis_history) // 2,
            settings.CONTEXT_WINDOW_MINUTES,
            "redis",
        )
        return redis_history

    try:
        channel, chat_id = _context_identity(user_id)
        context_turns = await load_context_window(
            channel=channel,
            chat_id=chat_id,
            domain=get_profile().name,
            now=now,
        )
    except Exception as exc:
        error_code = getattr(exc, "sqlstate", None) or type(exc).__name__
        logger.warning(
            "Không đọc được lịch sử từ PostgreSQL error_code=%s",
            error_code,
        )
        context_turns = []

    history = _limit_context([
        message
        for question, answer, created_at in context_turns
        for message in (
            {
                "role": "user",
                "content": _clip(question),
                "created_at": created_at.isoformat(),
            },
            {
                "role": "assistant",
                "content": _clip(answer),
                "created_at": created_at.isoformat(),
            },
        )
    ])
    logger.info(
        "context: turns=%d window_min=%d source=%s",
        len(history) // 2,
        settings.CONTEXT_WINDOW_MINUTES,
        "db",
    )
    if not history:
        return []

    serialized_history = [
        json.dumps(message, ensure_ascii=False)
        for message in history
    ]
    try:
        raw_items = await get_redis().eval(
            _RESTORE_HISTORY_IF_EMPTY_SCRIPT,
            1,
            _memory_key(user_id),
            settings.CONTEXT_WINDOW_MINUTES * 60,
            *serialized_history,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Không nạp lại được memory vào Redis (user_id=%s): %s",
            user_id,
            exc,
        )
        return history
    cached_history = [
        message
        for message in (json.loads(item) for item in raw_items)
        if _is_within_window(message, cutoff)
    ]
    return cached_history or history


async def append_turn(
    user_id: str,
    question: str,
    answer: str,
    focus: str | None = None,
) -> None:
    """Ghi một lượt hỏi-đáp, giữ tối đa CONTEXT_MAX_TURNS lượt."""
    key = _memory_key(user_id)
    max_items = settings.CONTEXT_MAX_TURNS * 2  # mỗi lượt là 2 phần tử
    turns = _turn_messages(question, answer, focus)
    try:
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.rpush(key, *turns)
            pipe.ltrim(key, -max_items, -1)
            pipe.expire(key, settings.CONTEXT_WINDOW_MINUTES * 60)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không ghi được memory (user_id=%s): %s", user_id, exc)


async def append_turn_once(
    user_id: str,
    question: str,
    answer: str,
    message_id: str,
    focus: str | None = None,
) -> bool:
    """Append one inbound turn idempotently; unlike append_turn, Redis failures propagate."""
    digest = hashlib.sha256(
        f"{_key(user_id)}\0{message_id}".encode("utf-8")
    ).hexdigest()
    marker_key = f"{settings.REDIS_KEY_PREFIX}:memory:inbound:{digest}"
    max_items = settings.CONTEXT_MAX_TURNS * 2
    turns = _turn_messages(question, answer, focus)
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
            settings.CONTEXT_WINDOW_MINUTES * 60,
        )
    )


async def clear_history(user_id: str) -> None:
    """Clear a user's Redis and PostgreSQL conversation history."""

    async def clear_redis_history() -> None:
        await get_redis().delete(_memory_key(user_id))

    results = await asyncio.gather(
        clear_redis_history(),
        delete_chat_turns(_key(user_id)),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
