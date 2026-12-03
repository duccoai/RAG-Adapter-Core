from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.exceptions import AppBaseException
from app.core.security import require_api_key
from app.db.chat_history_store import save_chat_turn
from app.domain.schema_factory import get_disclaimer, get_response_model
from app.schemas.chat_schema import ChatRequest, ChatResponseBase
from app.services.chat_memory import clear_history
from app.services.chat_memory_service import answer_with_memory

ChatResponse = get_response_model()

router = APIRouter(
    prefix="/chat",
    tags=["Chat"],
    dependencies=[Depends(require_api_key)],
)

@router.post("", response_model=ChatResponse, summary="Tạo phản hồi dựa trên tài liệu")
async def chat_with_bot(payload: ChatRequest):
    user_key = f"http:{payload.user_id}"
    ai_result = await answer_with_memory(
        user_id=user_key,
        message=payload.message,
        category=payload.category,
    )
    await save_chat_turn(
        user_key=user_key,
        request_id=str(uuid4()),
        question=payload.message,
        answer=ai_result.answer,
    )
    extra_fields = {
        field_name: getattr(ai_result, field_name)
        for field_name in ChatResponse.model_fields
        if field_name not in ChatResponseBase.model_fields
    }
    return ChatResponse(
        reply=ai_result.answer,
        sources=ai_result.sources,
        disclaimer=get_disclaimer(ai_result),
        urgency_flag=ai_result.urgency_flag,
        is_mock=False,
        **extra_fields,
    )



class ResetMemoryRequest(BaseModel):
    user_id: str = Field(..., min_length=1)

@router.post("/memory/reset", summary="Xóa lịch sử hội thoại của một người dùng")
async def reset_memory(payload: ResetMemoryRequest):
    await clear_history(f"http:{payload.user_id}")
    return {"success": True}
