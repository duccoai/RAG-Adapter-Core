from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.exceptions import AppBaseException
from app.core.security import require_api_key
from app.db.chat_history_store import save_chat_turn
from app.domain.registry import domain_context, list_domains
from app.domain.schema_factory import (
    get_disclaimer,
    get_response_model,
    response_extra_fields,
)
from app.schemas.chat_schema import ChatRequest
from app.services.chat_memory import _key, clear_history
from app.services.chat_memory_service import answer_with_memory

ChatResponse = get_response_model()

router = APIRouter(
    prefix="/chat",
    tags=["Chat"],
    dependencies=[Depends(require_api_key)],
)

@router.post("", response_model=ChatResponse, summary="Tạo phản hồi dựa trên tài liệu")
async def chat_with_bot(payload: ChatRequest):
    if payload.domain is not None:
        if payload.domain not in list_domains():
            raise HTTPException(status_code=422, detail=f"Domain không hợp lệ: {payload.domain}")
        active_domain = payload.domain
    else:
        active_domain = list_domains()[0] if list_domains() else "default"

    with domain_context(active_domain):
        user_key = f"http:{payload.user_id}"
        ai_result = await answer_with_memory(
            user_id=user_key,
            message=payload.message,
            category=payload.category,
        )
        await save_chat_turn(
            user_key=_key(user_key),
            request_id=str(uuid4()),
            question=payload.message,
            answer=ai_result.answer,
        )
        extras = {
            field: getattr(ai_result, field, None)
            for field in response_extra_fields()
        }
        return ChatResponse(
            reply=ai_result.answer,
            sources=ai_result.sources,
            notices=getattr(ai_result, "notices", []),
            disclaimer=get_disclaimer(),
            urgency_flag=ai_result.urgency_flag,
            is_mock=False,
            **extras,
        )



class ResetMemoryRequest(BaseModel):
    user_id: str = Field(..., min_length=1)

@router.post("/memory/reset", summary="Xóa lịch sử hội thoại của một người dùng")
async def reset_memory(payload: ResetMemoryRequest):
    await clear_history(f"http:{payload.user_id}")
    return {"success": True}
