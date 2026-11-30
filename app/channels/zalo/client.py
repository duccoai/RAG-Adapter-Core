import asyncio
import logging
from typing import Any

import httpx

from app.channels.outbound_retry import (
    MAX_OUTBOUND_ATTEMPTS,
    is_preconnect_error,
    outbound_request_timeout,
    resolve_outbound_deadline,
    retry_delay,
    retry_fits_budget,
)
from app.channels.zalo.token_store import get_access_token, refresh_access_token
from app.core.exceptions import AppBaseException, TransientServiceException

logger = logging.getLogger(__name__)

ZALO_CS_MESSAGE_PATH = "/v3.0/oa/message/cs"  # [XÁC MINH] phiên bản API gửi tin
# Mã lỗi Zalo cho access token sai/hết hạn [XÁC MINH]
ZALO_TOKEN_INVALID_CODES = frozenset({-216, -124})

_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        from app.core.config import settings

        _http_client = httpx.AsyncClient(timeout=settings.ZALO_REQUEST_TIMEOUT)
    return _http_client


async def close_zalo_client() -> None:
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


async def send_text(
    user_id: str,
    text: str,
    *,
    deadline: float | None = None,
) -> None:
    """Gửi một tin văn bản tới người dùng qua OA customer-service message.

    Endpoint, header và body theo tài liệu Zalo [XÁC MINH]:
        POST {ZALO_API_BASE_URL}/v3.0/oa/message/cs
        header: access_token: <token>
        body:   {"recipient": {"user_id": "<user_id>"}, "message": {"text": "<text>"}}

    Retry lỗi connect và 5xx an toàn tối đa một lần. Timeout không retry vì
    Zalo có thể đã nhận tin; worker giữ checkpoint và chuyển lỗi sang dead-letter.
    """
    from app.core.config import settings

    deadline = resolve_outbound_deadline(
        deadline,
        settings.INBOUND_MESSAGE_TIMEOUT_SECONDS,
    )
    token = await get_access_token()
    status, body = await _post_with_safe_retries(user_id, text, token, deadline)

    if status == 200 and _is_token_invalid(body):
        logger.info("Token Zalo không hợp lệ khi gửi tin, làm mới rồi gửi lại user_id=%s", user_id)
        token = await refresh_access_token(token)
        status, body = await _post_with_safe_retries(user_id, text, token, deadline)

    _raise_for_zalo_error(status, body, user_id)


async def _post_with_safe_retries(
    user_id: str,
    text: str,
    token: str,
    deadline: float,
) -> tuple[int, dict[str, Any]]:
    from app.core.config import settings

    request_timeout = settings.ZALO_REQUEST_TIMEOUT
    for attempt in range(MAX_OUTBOUND_ATTEMPTS):
        try:
            status, body = await _post_cs_message(user_id, text, token, deadline)
        except TransientServiceException:
            if attempt + 1 == MAX_OUTBOUND_ATTEMPTS:
                raise
            delay = retry_delay(attempt)
            if not retry_fits_budget(delay, deadline, request_timeout):
                raise
            await asyncio.sleep(delay)
            continue

        if 500 <= status < 600 and attempt + 1 < MAX_OUTBOUND_ATTEMPTS:
            delay = retry_delay(attempt)
            if not retry_fits_budget(delay, deadline, request_timeout):
                raise TransientServiceException(
                    "Không đủ ngân sách để retry gửi tin Zalo."
                )
            await asyncio.sleep(delay)
            continue
        return status, body

    raise RuntimeError("Zalo retry loop ended without a result.")


async def _post_cs_message(
    user_id: str,
    text: str,
    token: str,
    deadline: float,
) -> tuple[int, dict[str, Any]]:
    from app.core.config import settings

    url = f"{settings.ZALO_API_BASE_URL}{ZALO_CS_MESSAGE_PATH}"
    payload = {"recipient": {"user_id": user_id}, "message": {"text": text}}
    timeout = outbound_request_timeout(deadline, settings.ZALO_REQUEST_TIMEOUT)
    if timeout <= 0:
        raise TransientServiceException("Hết ngân sách thời gian trước khi gửi tin Zalo.")

    try:
        response = await asyncio.wait_for(
            _get_http_client().post(
                url,
                headers={"access_token": token},
                json=payload,
                timeout=timeout,
            ),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "Timeout gửi Zalo user_id=%s; không retry vì trạng thái gửi không xác định",
            user_id,
        )
        raise AppBaseException(
            "Timeout khi gửi tin Zalo; trạng thái gửi chưa xác định.",
            status_code=503,
            retryable=False,
        ) from None
    except httpx.HTTPError as exc:
        if not is_preconnect_error(exc):
            logger.warning(
                "Lỗi HTTP không an toàn để retry Zalo user_id=%s error=%s",
                user_id,
                type(exc).__name__,
            )
            raise AppBaseException(
                "Lỗi khi gửi tin Zalo; trạng thái gửi chưa xác định.",
                status_code=503,
                retryable=False,
            ) from None
        logger.warning(
            "Không thể kết nối Zalo OpenAPI user_id=%s error=%s",
            user_id,
            type(exc).__name__,
        )
        raise TransientServiceException("Không kết nối được tới Zalo OpenAPI.") from None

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
