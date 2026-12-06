import asyncio
import logging
import math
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
from app.core.exceptions import AppBaseException, TransientServiceException

logger = logging.getLogger(__name__)

TELEGRAM_SEND_MESSAGE_METHOD = "sendMessage"

_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        from app.core.config import settings

        _http_client = httpx.AsyncClient(timeout=settings.TELEGRAM_REQUEST_TIMEOUT)
    return _http_client


async def close_telegram_client() -> None:
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


async def send_message(
    chat_id: int | str,
    text: str,
    *,
    deadline: float | None = None,
) -> None:
    """Gửi một tin văn bản tới chat Telegram qua Bot API.

    POST {TELEGRAM_API_BASE_URL}/bot<TOKEN>/sendMessage
    body includes link_preview_options with previews disabled.

    Telegram 429 được retry sau đúng retry_after; lỗi connect và 5xx an toàn có
    tối đa một lần retry. Timeout không retry vì Telegram có thể đã nhận tin.
    URL chứa token nên tuyệt đối không được đưa vào log hoặc thông điệp lỗi.
    """
    from app.core.config import settings

    url = _build_send_message_url()
    payload = {
        "chat_id": chat_id,
        "text": text,
        "link_preview_options": {"is_disabled": True},
    }
    deadline = resolve_outbound_deadline(
        deadline,
        settings.INBOUND_MESSAGE_TIMEOUT_SECONDS,
    )
    request_timeout = settings.TELEGRAM_REQUEST_TIMEOUT

    for attempt in range(MAX_OUTBOUND_ATTEMPTS):
        try:
            status, body = await _post(url, payload, chat_id, deadline)
        except TransientServiceException:
            if attempt + 1 == MAX_OUTBOUND_ATTEMPTS:
                raise
            delay = retry_delay(attempt)
            if not retry_fits_budget(delay, deadline, request_timeout):
                raise
            await asyncio.sleep(delay)
            continue

        if status == 429 and attempt + 1 < MAX_OUTBOUND_ATTEMPTS:
            retry_after = _retry_after_seconds(body)
            if retry_after is not None:
                if not retry_fits_budget(retry_after, deadline, request_timeout):
                    raise TransientServiceException(
                        "Telegram rate limit vượt quá ngân sách thời gian gửi."
                    )
                await asyncio.sleep(retry_after)
                continue

        if 500 <= status < 600 and attempt + 1 < MAX_OUTBOUND_ATTEMPTS:
            delay = retry_delay(attempt)
            if not retry_fits_budget(delay, deadline, request_timeout):
                raise TransientServiceException(
                    "Không đủ ngân sách để retry gửi tin Telegram."
                )
            await asyncio.sleep(delay)
            continue

        _raise_for_telegram_error(status, body, chat_id)
        return

    raise RuntimeError("Telegram retry loop ended without a result.")


def _build_send_message_url() -> str:
    from app.core.config import settings

    token = settings.TELEGRAM_BOT_TOKEN
    bot_token = token.get_secret_value().strip() if token else ""
    if not bot_token:
        raise AppBaseException("Chưa cấu hình TELEGRAM_BOT_TOKEN.", status_code=503)
    return f"{settings.TELEGRAM_API_BASE_URL}/bot{bot_token}/{TELEGRAM_SEND_MESSAGE_METHOD}"


async def _post(
    url: str,
    payload: dict[str, Any],
    chat_id: int | str,
    deadline: float,
) -> tuple[int, dict[str, Any]]:
    from app.core.config import settings

    timeout = outbound_request_timeout(deadline, settings.TELEGRAM_REQUEST_TIMEOUT)
    if timeout <= 0:
        raise TransientServiceException(
            "Hết ngân sách thời gian trước khi gửi tin Telegram."
        )

    try:
        response = await asyncio.wait_for(
            _get_http_client().post(url, json=payload, timeout=timeout),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "Timeout gửi Telegram chat_id=%s; không retry vì trạng thái gửi không xác định",
            chat_id,
        )
        raise AppBaseException(
            "Timeout khi gửi tin Telegram; trạng thái gửi chưa xác định.",
            status_code=503,
            retryable=False,
        ) from None
    except httpx.HTTPError as exc:
        if not is_preconnect_error(exc):
            logger.warning(
                "Lỗi HTTP không an toàn để retry Telegram chat_id=%s error=%s",
                chat_id,
                type(exc).__name__,
            )
            raise AppBaseException(
                "Lỗi khi gửi tin Telegram; trạng thái gửi chưa xác định.",
                status_code=503,
                retryable=False,
            ) from None
        # Không chain exc (from None): thông điệp httpx có thể chứa URL kèm token
        logger.warning(
            "Không thể kết nối Telegram Bot API chat_id=%s error=%s",
            chat_id,
            type(exc).__name__,
        )
        raise TransientServiceException("Không kết nối được tới Telegram Bot API.") from None

    try:
        body = response.json()
    except ValueError:
        body = None
    return response.status_code, body if isinstance(body, dict) else {}


def _retry_after_seconds(body: dict[str, Any]) -> float | None:
    parameters = body.get("parameters")
    if not isinstance(parameters, dict):
        return None
    retry_after = parameters.get("retry_after")
    if (
        isinstance(retry_after, bool)
        or not isinstance(retry_after, (int, float))
        or not math.isfinite(retry_after)
        or retry_after < 0
    ):
        return None
    return float(retry_after)


def _raise_for_telegram_error(status: int, body: dict[str, Any], chat_id: int | str) -> None:
    if status == 429 or status >= 500:
        logger.warning("Telegram Bot API tạm thời lỗi status=%s chat_id=%s", status, chat_id)
        raise TransientServiceException("Telegram Bot API đang tạm thời không khả dụng.")

    # Thành công phải có HTTP 2xx và ok=true; body rỗng/không phải JSON không được coi là OK
    if 200 <= status < 300 and body.get("ok") is True:
        return

    logger.warning(
        "Gửi tin Telegram thất bại status=%s chat_id=%s description=%s",
        status,
        chat_id,
        body.get("description"),
    )
    raise AppBaseException("Gửi tin Telegram thất bại.", status_code=503)
