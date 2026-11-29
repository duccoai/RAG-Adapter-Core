import logging

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import ValidationError

from app.channels.registry import get_adapter
from app.channels.telegram.schemas import TelegramUpdate
from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.services.inbound_dispatcher import handle_inbound

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/telegram", tags=["Telegram"])


@router.post("/webhook", summary="Nhận sự kiện webhook từ Telegram Bot API")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    if not settings.TELEGRAM_ENABLED:
        raise AppBaseException("Kênh Telegram chưa được bật.", status_code=503)
    if settings.TELEGRAM_WEBHOOK_SECRET is None:
        raise AppBaseException("Webhook Telegram chưa được cấu hình.", status_code=503)

    raw_body = await request.body()
    adapter = get_adapter("telegram")

    if not adapter.verify_request(raw_body, request.headers):
        logger.warning("Webhook Telegram sai secret token")
        raise AppBaseException("Secret token webhook không hợp lệ.", status_code=403)

    try:
        TelegramUpdate.model_validate_json(raw_body)
    except (ValueError, ValidationError) as exc:
        raise AppBaseException("Payload webhook không hợp lệ.", status_code=400) from exc

    message = adapter.parse_update(raw_body)
    if message is None:
        return {"success": True, "ignored": True}

    background_tasks.add_task(handle_inbound, message)
    return {"success": True, "ignored": False}
