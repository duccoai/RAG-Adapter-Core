import asyncio
import logging
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.db.pgvector_store import get_db_pool

logger = logging.getLogger(__name__)

# migrations/ nằm ở gốc dự án (cạnh app/), đồng thời được copy vào image Docker
_CHAT_HISTORY_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2] / "migrations" / "001_chat_history.sql"
)
_CHAT_HISTORY_INIT_LOCK_KEY = "rag_adapter_core:init_chat_turns"

_MAX_WRITE_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 0.25
_INSERT_CHAT_TURN_SQL = """
    INSERT INTO chat_turns (
        user_key,
        request_id,
        user_message,
        assistant_message
    )
    VALUES ($1, $2, $3, $4)
    ON CONFLICT (user_key, request_id) DO NOTHING
"""
_SELECT_RECENT_CHAT_TURNS_SQL = """
    SELECT user_message, assistant_message
    FROM (
        SELECT id, user_message, assistant_message, created_at
        FROM chat_turns
        WHERE user_key = $1
          AND created_at >= NOW() - ($2::double precision * INTERVAL '1 second')
        ORDER BY created_at DESC, id DESC
        LIMIT $3
    ) AS recent_turns
    ORDER BY created_at ASC, id ASC
"""
_SELECT_CONTEXT_WINDOW_SQL = """
    SELECT user_message, assistant_message, created_at
    FROM chat_turns
    WHERE user_key = $1
      AND created_at >= $2::timestamptz
          - ($3::double precision * INTERVAL '1 second')
    ORDER BY created_at DESC, id DESC
    LIMIT $4
"""
_DELETE_CHAT_TURNS_SQL = "DELETE FROM chat_turns WHERE user_key = $1"
_DELETE_EXPIRED_CHAT_TURNS_SQL = """
    DELETE FROM chat_turns
    WHERE created_at < NOW() - make_interval(days => $1)
"""


class ChatHistoryPersistenceError(RuntimeError):
    """Raised after chat history persistence retries are exhausted."""

    def __init__(self, user_key: str, request_id: str, error_code: str):
        super().__init__("Chat history persistence failed after retries.")
        self.user_key = user_key
        self.request_id = request_id
        self.error_code = error_code


async def init_chat_history_table() -> None:
    """Tạo bảng chat_turns và index nếu chưa có (idempotent).

    Khóa advisory giữ trong transaction để app và worker khởi động cùng lúc
    không đua nhau CREATE TABLE IF NOT EXISTS (dễ gây lỗi trùng pg_type).
    """
    migration_sql = _CHAT_HISTORY_MIGRATION_PATH.read_text(encoding="utf-8")
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))",
                _CHAT_HISTORY_INIT_LOCK_KEY,
            )
            await connection.execute(migration_sql)
    logger.info("Bảng chat_turns đã sẵn sàng")


async def save_chat_turn(
    user_key: str,
    request_id: str,
    question: str,
    answer: str,
) -> None:
    for attempt in range(1, _MAX_WRITE_ATTEMPTS + 1):
        try:
            pool = await get_db_pool()
            async with pool.acquire() as connection:
                await connection.execute(
                    _INSERT_CHAT_TURN_SQL,
                    user_key,
                    request_id,
                    question,
                    answer,
                )
            return
        except Exception as exc:
            error_code = getattr(exc, "sqlstate", None) or type(exc).__name__
            logger.warning(
                "Chat history write failed user_key=%s request_id=%s "
                "attempt=%d/%d error_code=%s",
                user_key,
                request_id,
                attempt,
                _MAX_WRITE_ATTEMPTS,
                error_code,
            )
            if attempt == _MAX_WRITE_ATTEMPTS:
                raise ChatHistoryPersistenceError(
                    user_key,
                    request_id,
                    error_code,
                ) from None
            await asyncio.sleep(_RETRY_DELAY_SECONDS * (2 ** (attempt - 1)))


async def load_recent_chat_turns(
    user_key: str,
    *,
    limit: int,
    within_seconds: int,
) -> list[tuple[str, str]]:
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        rows = await connection.fetch(
            _SELECT_RECENT_CHAT_TURNS_SQL,
            user_key,
            float(within_seconds),
            limit,
        )
    return [
        (row["user_message"], row["assistant_message"])
        for row in rows
    ]


async def load_context_window(
    channel: str,
    chat_id: str,
    domain: str,
    now: datetime,
) -> list[tuple[str, str, datetime]]:
    if channel == "zalo":
        user_key = f"{domain}:{chat_id}"
    else:
        user_key = f"{domain}:{channel}:{chat_id}"

    pool = await get_db_pool()
    async with pool.acquire() as connection:
        rows = await connection.fetch(
            _SELECT_CONTEXT_WINDOW_SQL,
            user_key,
            now,
            float(settings.REDIS_MEMORY_TTL_SECONDS),
            settings.REDIS_MEMORY_MAX_TURNS,
        )
    return [
        (row["user_message"], row["assistant_message"], row["created_at"])
        for row in reversed(rows)
    ]


async def delete_chat_turns(user_key: str) -> None:
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        await connection.execute(_DELETE_CHAT_TURNS_SQL, user_key)


async def delete_expired_chat_turns(retention_days: int) -> int:
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        status = await connection.execute(
            _DELETE_EXPIRED_CHAT_TURNS_SQL,
            retention_days,
        )
    return int(status.rsplit(" ", 1)[-1])
