import asyncio
import logging

from app.db.pgvector_store import get_db_pool

logger = logging.getLogger(__name__)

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


class ChatHistoryPersistenceError(RuntimeError):
    """Raised after chat history persistence retries are exhausted."""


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
                "Chat history write failed attempt=%d/%d error_code=%s",
                attempt,
                _MAX_WRITE_ATTEMPTS,
                error_code,
            )
            if attempt == _MAX_WRITE_ATTEMPTS:
                raise ChatHistoryPersistenceError(
                    "Chat history persistence failed after retries."
                ) from None
            await asyncio.sleep(_RETRY_DELAY_SECONDS * (2 ** (attempt - 1)))
