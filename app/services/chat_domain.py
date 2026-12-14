import logging

from redis.asyncio import Redis

from app.core.config import settings
from app.domain.registry import list_domains

logger = logging.getLogger(__name__)


def default_chat_domain() -> str:
    """Miền dùng khi người dùng chưa chọn: lấy từ DOMAIN_PROFILE của cấu hình."""
    return settings.DOMAIN_PROFILE


def chat_domain_key(channel: str, chat_id: str) -> str:
    """Khoá Redis lưu miền đã chọn của một cuộc trò chuyện: <prefix>:chat_domain:<channel>:<chat_id>."""
    return f"{settings.REDIS_KEY_PREFIX}:chat_domain:{channel}:{chat_id}"


async def resolve_chat_domain(redis: Redis, channel: str, chat_id: str) -> str:
    """Trả miền đã chọn nếu còn hợp lệ, ngược lại trả miền mặc định."""
    stored = await redis.get(chat_domain_key(channel, chat_id))
    if stored is None:
        return default_chat_domain()
    if stored not in list_domains():
        logger.warning(
            "Miền đã lưu không còn hợp lệ, dùng miền mặc định (channel=%s)",
            channel,
        )
        return default_chat_domain()
    return stored


async def set_chat_domain(redis: Redis, channel: str, chat_id: str, domain: str) -> None:
    """Lưu lựa chọn miền; lựa chọn không hết hạn cho đến khi người dùng đổi."""
    await redis.set(chat_domain_key(channel, chat_id), domain)
