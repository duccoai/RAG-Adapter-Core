import asyncio
import json
import logging
import time
from collections.abc import Mapping
from hashlib import sha256
from typing import TypedDict
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.channels.base import InboundMessage
from app.channels.messages import FALLBACK_TEXT
from app.channels.registry import initialize_adapters
from app.channels.telegram.client import close_telegram_client
from app.channels.zalo.client import close_zalo_client
from app.core.config import settings
from app.domain.schema_factory import get_answer_model
from app.domain.profile import get_profile
from app.schemas.answer import answer_focus
from app.core.exceptions import AppBaseException
from app.db.chat_history_store import (
    ChatHistoryPersistenceError,
    save_chat_turn,
)
from app.db.pgvector_store import close_db_pool, init_vector_db
from app.db.redis_cache import close_redis, get_redis
from app.domain.registry import domain_context
from app.services.chat_domain import resolve_chat_domain
from app.services.chat_memory import _key, append_turn_once
from app.services.inbound_dispatcher import (
    handle_inbound,
    memory_user_id,
    prepare_inbound,
)
from app.services.inbound_queue import (
    deserialize_inbound,
    inbound_consumer_group,
    inbound_stream_key,
)

logger = logging.getLogger(__name__)


class InboundJobState(TypedDict):
    result: str | None
    chunks: list[str]
    sent_chunks: int
    history_appended: bool
    domain: str


_DEAD_LETTER_SCRIPT = """
if redis.call("SET", KEYS[1], "1", "NX", "EX", ARGV[1]) then
    local entry_id = redis.pcall(
        "XADD", KEYS[2], "*",
        "data", ARGV[2],
        "source_entry_id", ARGV[3],
        "attempts", ARGV[4],
        "error_type", ARGV[5],
        "error", ARGV[6]
    )
    if type(entry_id) == "table" and entry_id.err then
        redis.call("DEL", KEYS[1])
        return entry_id
    end
end
return 1
"""


async def ensure_consumer_group() -> None:
    try:
        await get_redis().xgroup_create(
            name=inbound_stream_key(),
            groupname=inbound_consumer_group(),
            id="0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def read_next_message(
    redis: Redis,
    consumer_name: str,
) -> tuple[str, dict[str, str]] | None:
    stream = inbound_stream_key()
    reclaimed = await redis.xautoclaim(
        stream,
        inbound_consumer_group(),
        consumer_name,
        min_idle_time=int(settings.INBOUND_QUEUE_RETRY_DELAY_SECONDS * 1000),
        start_id="0-0",
        count=1,
    )
    if reclaimed[1]:
        return reclaimed[1][0]

    messages = await redis.xreadgroup(
        inbound_consumer_group(),
        consumer_name,
        {stream: ">"},
        count=1,
        block=1000,
    )
    if messages:
        return messages[0][1][0]
    return None


async def process_message(
    redis: Redis,
    entry_id: str,
    fields: Mapping[str, str],
) -> bool:
    user_key, request_id = _request_log_context(fields)
    dead_letter_marker = _dead_letter_marker_key(entry_id)
    if await redis.exists(dead_letter_marker):
        try:
            await _ack(redis, entry_id)
        except Exception as exc:
            logger.error(
                "Không thể ACK inbound đã chuyển dead-letter "
                "user_key=%s request_id=%s error_type=%s",
                user_key,
                request_id,
                type(exc).__name__,
            )
            return False
        return True

    try:
        deadline = time.monotonic() + settings.INBOUND_MESSAGE_TIMEOUT_SECONDS
        await asyncio.wait_for(
            _process_delivery(redis, fields, deadline=deadline),
            timeout=settings.INBOUND_MESSAGE_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        if isinstance(exc, ChatHistoryPersistenceError):
            logger.error(
                "Chat history persistence failed user_key=%s request_id=%s "
                "error_code=%s",
                exc.user_key,
                exc.request_id,
                exc.error_code,
            )
        else:
            logger.error(
                "Xử lý inbound thất bại user_key=%s request_id=%s error_type=%s",
                user_key,
                request_id,
                type(exc).__name__,
            )
        try:
            attempts = await redis.incr(_attempt_key(entry_id))
            await redis.expire(
                _attempt_key(entry_id),
                settings.INBOUND_JOB_STATE_TTL_SECONDS,
            )
            retryable = not isinstance(exc, AppBaseException) or exc.retryable
            if retryable and attempts < settings.INBOUND_QUEUE_MAX_ATTEMPTS:
                logger.warning(
                    "Inbound giữ pending để retry entry_id=%s attempt=%s",
                    entry_id,
                    attempts,
                )
                return False

            await _write_dead_letter(redis, entry_id, fields, attempts, exc)
            await _notify_dead_letter(fields, entry_id)
            await _ack(redis, entry_id)
            return True
        except Exception as exc:
            logger.error(
                "Không thể hoàn tất retry/dead-letter inbound "
                "user_key=%s request_id=%s error_type=%s",
                user_key,
                request_id,
                type(exc).__name__,
            )
            return False

    try:
        await _ack(redis, entry_id)
    except Exception as exc:
        logger.error(
            "Không thể ACK inbound user_key=%s request_id=%s error_type=%s",
            user_key,
            request_id,
            type(exc).__name__,
        )
        return False
    return True


async def _process_delivery(
    redis: Redis,
    fields: Mapping[str, str],
    *,
    deadline: float | None = None,
) -> None:
    message = deserialize_inbound(_stream_data(fields))
    state_key = _job_state_key(message.channel, message.message_id)
    state = await _load_or_prepare(redis, state_key, message)
    result_json = state["result"]

    # Toàn bộ bước ghi lịch sử và gửi trả lời dùng đúng miền đã lưu cho lượt hỏi này
    with domain_context(state["domain"]):
        if result_json is not None and not state["history_appended"]:
            result = get_answer_model().model_validate_json(result_json)
            await append_turn_once(
                memory_user_id(message),
                question=(message.text or "").strip(),
                answer=result.answer,
                message_id=f"{message.channel}:{message.message_id}",
                focus=answer_focus(result),
            )
            state["history_appended"] = True
            await _save_job_state(redis, state_key, state)

        async def record_sent_chunks(sent_chunks: int) -> None:
            state["sent_chunks"] = sent_chunks
            await _save_job_state(redis, state_key, state)

        await handle_inbound(
            message,
            chunks=state["chunks"],
            sent_chunks=state["sent_chunks"],
            persist_history=False,
            on_chunk_sent=record_sent_chunks,
            deadline=deadline,
        )

        if result_json is not None:
            result = get_answer_model().model_validate_json(result_json)
            await save_chat_turn(
                user_key=_key(memory_user_id(message)),
                request_id=message.message_id,
                question=(message.text or "").strip(),
                answer=result.answer,
            )


async def _load_or_prepare(
    redis: Redis,
    state_key: str,
    message: InboundMessage,
) -> InboundJobState:
    raw_state = await redis.get(state_key)
    if raw_state is not None:
        return _decode_job_state(raw_state)

    domain = await resolve_chat_domain(redis, message.channel, message.sender_id)
    with domain_context(domain):
        result, chunks = await prepare_inbound(
            message,
            persist_history=False,
            redis=redis,
            domain=domain,
        )
    state: InboundJobState = {
        "result": result.model_dump_json() if result is not None else None,
        "chunks": chunks,
        "sent_chunks": 0,
        "history_appended": False,
        "domain": domain,
    }
    saved = await redis.set(
        state_key,
        json.dumps(state, ensure_ascii=False),
        ex=settings.INBOUND_JOB_STATE_TTL_SECONDS,
        nx=True,
    )
    if saved:
        return state

    raw_state = await redis.get(state_key)
    if raw_state is None:
        raise RuntimeError("Inbound state disappeared while saving generated answer.")
    return _decode_job_state(raw_state)


def _decode_job_state(raw_state: str) -> InboundJobState:
    state = json.loads(raw_state)
    if (
        not isinstance(state, dict)
        or not {"result", "chunks", "sent_chunks", "history_appended"}.issubset(state)
        or not isinstance(state.get("result"), (str, type(None)))
        or not isinstance(state.get("chunks"), list)
        or not state["chunks"]
        or not all(isinstance(chunk, str) for chunk in state["chunks"])
        or not isinstance(state.get("sent_chunks"), int)
        or isinstance(state.get("sent_chunks"), bool)
        or not isinstance(state.get("history_appended"), bool)
    ):
        raise ValueError("Invalid persisted inbound state.")
    result = state["result"]
    chunks = state["chunks"]
    sent_chunks = state["sent_chunks"]
    history_appended = state["history_appended"]
    # State cũ chưa có domain được coi là miền mặc định
    domain = state.get("domain", settings.DOMAIN_PROFILE)
    if not isinstance(domain, str) or not domain:
        raise ValueError("Persisted inbound domain is invalid.")
    if not 0 <= sent_chunks <= len(chunks):
        raise ValueError("Persisted inbound chunk progress is out of range.")
    return {
        "result": result,
        "chunks": chunks,
        "sent_chunks": sent_chunks,
        "history_appended": history_appended,
        "domain": domain,
    }


async def _save_job_state(
    redis: Redis,
    state_key: str,
    state: InboundJobState,
) -> None:
    await redis.set(
        state_key,
        json.dumps(state, ensure_ascii=False),
        ex=settings.INBOUND_JOB_STATE_TTL_SECONDS,
    )


def _job_state_key(channel: str, message_id: str) -> str:
    digest = sha256(f"{channel}\0{message_id}".encode("utf-8")).hexdigest()
    return f"{settings.REDIS_KEY_PREFIX}:inbound:state:{digest}"


def _attempt_key(entry_id: str) -> str:
    digest = sha256(entry_id.encode("utf-8")).hexdigest()
    return f"{settings.REDIS_KEY_PREFIX}:inbound:attempts:{digest}"


def _dead_letter_marker_key(entry_id: str) -> str:
    digest = sha256(entry_id.encode("utf-8")).hexdigest()
    return f"{settings.REDIS_KEY_PREFIX}:inbound:dead-lettered:{digest}"


def _dead_letter_stream_key() -> str:
    return f"{inbound_stream_key()}:dead"


def _stream_data(fields: Mapping[str, str]) -> str:
    data = fields.get("data")
    if data is None:
        data = fields.get("payload")
    if data is None:
        raise ValueError("Inbound stream entry is missing its data field.")
    return data


def _request_log_context(fields: Mapping[str, str]) -> tuple[str, str]:
    try:
        message = deserialize_inbound(_stream_data(fields))
    except Exception:
        return "unknown", "unknown"
    return memory_user_id(message), message.message_id


async def _write_dead_letter(
    redis: Redis,
    entry_id: str,
    fields: Mapping[str, str],
    attempts: int,
    exc: Exception,
) -> None:
    error = str(exc).replace("\r", " ").replace("\n", " ")[:500]
    await redis.eval(
        _DEAD_LETTER_SCRIPT,
        2,
        _dead_letter_marker_key(entry_id),
        _dead_letter_stream_key(),
        settings.INBOUND_JOB_STATE_TTL_SECONDS,
        _stream_data(fields),
        entry_id,
        attempts,
        type(exc).__name__,
        error,
    )


async def _notify_dead_letter(fields: Mapping[str, str], entry_id: str) -> None:
    try:
        message = deserialize_inbound(_stream_data(fields))
        from app.channels.registry import get_adapter

        await get_adapter(message.channel).send_text(message.sender_id, FALLBACK_TEXT)
    except Exception as exc:
        logger.warning(
            "Không gửi được thông báo lỗi inbound entry_id=%s error_type=%s",
            entry_id,
            type(exc).__name__,
        )


async def _ack(redis: Redis, entry_id: str) -> None:
    await redis.xack(
        inbound_stream_key(),
        inbound_consumer_group(),
        entry_id,
    )


async def run_worker() -> None:
    get_profile()
    initialize_adapters()
    try:
        failure_handling_reserve = (
            settings.REDIS_SOCKET_TIMEOUT * 6
            + max(settings.TELEGRAM_REQUEST_TIMEOUT, settings.ZALO_REQUEST_TIMEOUT) * 3
        )
        if (
            settings.INBOUND_MESSAGE_TIMEOUT_SECONDS + failure_handling_reserve
            >= settings.INBOUND_QUEUE_RETRY_DELAY_SECONDS
        ):
            raise ValueError(
                "Inbound processing timeout plus failure handling reserve must be below "
                "the pending idle reclaim threshold."
            )
        await init_vector_db()
        redis = get_redis()
        await redis.ping()
        await ensure_consumer_group()

        consumer_name = f"worker-{uuid4().hex}"
        logger.info(
            "Inbound worker started stream=%s consumer=%s",
            inbound_stream_key(),
            consumer_name,
        )
        while True:
            entry = await read_next_message(redis, consumer_name)
            if entry is not None:
                await process_message(redis, entry[0], entry[1])
    finally:
        await close_telegram_client()
        await close_zalo_client()
        await close_db_pool()
        await close_redis()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
