import asyncio
import logging
from collections.abc import Mapping
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.channels.registry import initialize_adapters
from app.channels.telegram.client import close_telegram_client
from app.channels.zalo.client import close_zalo_client
from app.core.config import settings
from app.db.pgvector_store import close_db_pool, init_vector_db
from app.db.redis_cache import close_redis, get_redis
from app.services.inbound_dispatcher import handle_inbound
from app.services.inbound_queue import (
    deserialize_inbound,
    inbound_consumer_group,
    inbound_stream_key,
)

logger = logging.getLogger(__name__)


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
    try:
        payload = fields["payload"]
        message = deserialize_inbound(payload)
        await handle_inbound(message)
    except Exception:
        logger.exception("Xử lý inbound thất bại entry_id=%s; giữ lại để retry", entry_id)
        return False

    await redis.xack(
        inbound_stream_key(),
        inbound_consumer_group(),
        entry_id,
    )
    return True


async def run_worker() -> None:
    initialize_adapters()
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

    try:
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
