import logging
from typing import Any

import httpx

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


async def send_message(chat_id: int | str, text: str) -> None:
    """Gửi một tin văn bản tới chat Telegram qua Bot API.

    POST {TELEGRAM_API_BASE_URL}/bot<TOKEN>/sendMessage
    body: {"chat_id": <chat_id>, "text": "<text>"}

    Lỗi tạm thời (429, 5xx, lỗi kết nối) -> TransientServiceException.
    Lỗi khác (ok=false, body không phải JSON, thiếu token) -> AppBaseException.
    URL chứa token nên tuyệt đối không được đưa vào log hoặc thông điệp lỗi.
    """
    url = _build_send_message_url()
    payload = {"chat_id": chat_id, "text": text}
    status, body = await _post(url, payload, chat_id)
    _raise_for_telegram_error(status, body, chat_id)


def _build_send_message_url() -> str:
    from app.core.config import settings

    token = settings.TELEGRAM_BOT_TOKEN
    bot_token = token.get_secret_value().strip() if token else ""
    if not bot_token:
        raise AppBaseException("Chưa cấu hình TELEGRAM_BOT_TOKEN.", status_code=503)
    return f"{settings.TELEGRAM_API_BASE_URL}/bot{bot_token}/{TELEGRAM_SEND_MESSAGE_METHOD}"


async def _post(url: str, payload: dict[str, Any], chat_id: int | str) -> tuple[int, dict[str, Any]]:
    try:
        response = await _get_http_client().post(url, json=payload)
    except httpx.HTTPError as exc:
        # Không chain exc (from None): thông điệp httpx có thể chứa URL kèm token
        logger.warning(
            "Không kết nối được Telegram Bot API chat_id=%s error=%s",
            chat_id,
            type(exc).__name__,
        )
        raise TransientServiceException("Không kết nối được tới Telegram Bot API.") from None

    try:
        body = response.json()
    except ValueError:
        body = None
    return response.status_code, body if isinstance(body, dict) else {}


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
