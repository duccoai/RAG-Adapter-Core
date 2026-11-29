from api.v1 import chat, telegram, zalo
from fastapi import APIRouter

api_router = APIRouter()

# Đăng ký nhánh /chat, /zalo và /telegram vào /api/v1
api_router.include_router(chat.router)
api_router.include_router(zalo.router)
api_router.include_router(telegram.router)
