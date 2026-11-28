import logging
from typing import Any

import httpx

from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException
from app.db.redis_cache import get_redis
from app.services.zalo_token_store import get_access_token, refresh_access_token

logger = logging.getLogger(__name__)

ZALO_CS_MESSAGE_PATH = "/v3.0/oa/message/cs"  # [XÁC MINH] phiên bản API gửi tin
# Mã lỗi Zalo cho access token sai/hết hạn [XÁC MINH]
ZALO_TOKEN_INVALID_CODES = frozenset({-216, -124})

_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=settings.ZALO_REQUEST_TIMEOUT)
    return _http_client


async def close_zalo_client() -> None:
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


def _event_dedup_key(msg_id: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}:zalo:event:{msg_id}"


async def claim_event(msg_id: str) -> bool:
    """True nếu đây là lần đầu thấy msg_id. Redis lỗi thì trả True (fail-open) và log."""
    try:
        claimed = await get_redis().set(
            _event_dedup_key(msg_id),
            "1",
            nx=True,
            ex=settings.ZALO_EVENT_DEDUP_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - Redis lỗi thì ưu tiên trả lời, chấp nhận rủi ro trùng
        logger.warning("Không kiểm tra được msg_id=%s trên Redis, xử lý như sự kiện mới: %s", msg_id, exc)
        return True
    return bool(claimed)


async def send_text(user_id: str, text: str) -> None:
    """Gửi một tin văn bản tới người dùng qua OA customer-service message.

    Endpoint, header và body theo tài liệu Zalo [XÁC MINH]:
        POST {ZALO_API_BASE_URL}/v3.0/oa/message/cs
        header: access_token: <token>
        body:   {"recipient": {"user_id": "<user_id>"}, "message": {"text": "<text>"}}

    Nếu Zalo báo token hết hạn: refresh một lần rồi gửi lại. Lỗi khác: raise TransientServiceException hoặc AppBaseException.
    """
    token = await get_access_token()
    status, body = await _post_cs_message(user_id, text, token)

    if _is_token_invalid(body):
        logger.info("Token Zalo không hợp lệ khi gửi tin, làm mới rồi gửi lại user_id=%s", user_id)
        token = await refresh_access_token(token)
        status, body = await _post_cs_message(user_id, text, token)

    _raise_for_zalo_error(status, body, user_id)


async def _post_cs_message(user_id: str, text: str, token: str) -> tuple[int, dict[str, Any]]:
    url = f"{settings.ZALO_API_BASE_URL}{ZALO_CS_MESSAGE_PATH}"
    payload = {"recipient": {"user_id": user_id}, "message": {"text": text}}
    try:
        response = await _get_http_client().post(url, headers={"access_token": token}, json=payload)
    except httpx.HTTPError as exc:
        raise TransientServiceException("Không kết nối được tới Zalo OpenAPI.") from exc

    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body if isinstance(body, dict) else {}


def _is_token_invalid(body: dict[str, Any]) -> bool:
    return body.get("error") in ZALO_TOKEN_INVALID_CODES


def _raise_for_zalo_error(status: int, body: dict[str, Any], user_id: str) -> None:
    error = body.get("error")
    # Thành công phải có đúng trường error = 0; body rỗng/không phải JSON không được coi là OK
    if status == 200 and "error" in body and error in (0, None):
        return

    logger.warning("Gửi tin Zalo lỗi status=%s error=%s user_id=%s", status, error, user_id)
    if status == 429 or status >= 500:
        raise TransientServiceException("Zalo OpenAPI đang tạm thời không khả dụng.")
    raise AppBaseException(f"Gửi tin Zalo thất bại (mã lỗi {error}).", status_code=503)
