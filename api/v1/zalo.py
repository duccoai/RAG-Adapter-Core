import logging

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import ValidationError

from app.channels.zalo.schemas import ZaloWebhookEvent
from app.channels.registry import get_adapter
from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.services.inbound_dispatcher import handle_inbound

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/zalo", tags=["Zalo"])


@router.post("/webhook", summary="Nhận sự kiện webhook từ Zalo OA")
async def zalo_webhook(request: Request, background_tasks: BackgroundTasks):
    raw_body = await request.body()
    adapter = get_adapter("zalo")

    if settings.ZALO_OA_SECRET_KEY is None:
        raise AppBaseException("Webhook Zalo chưa được cấu hình.", status_code=503)

    if not adapter.verify_request(raw_body, request.headers):
        logger.warning("Webhook Zalo sai chữ ký")
        raise AppBaseException("Chữ ký webhook không hợp lệ.", status_code=401)

    try:
        ZaloWebhookEvent.model_validate_json(raw_body)
    except (ValueError, ValidationError) as exc:
        raise AppBaseException("Payload webhook không hợp lệ.", status_code=400) from exc

    message = adapter.parse_update(raw_body)
    if message is None:
        return {"success": True, "ignored": True}

    background_tasks.add_task(handle_inbound, message)
    return {"success": True, "ignored": False}
