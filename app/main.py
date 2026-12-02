import asyncio
import logging
import time
from contextlib import asynccontextmanager, suppress

from app.db.redis_cache import close_redis, init_redis
from api.v1.router import api_router
from app.core.config import settings
from app.domain.profile import get_profile
from app.core.exceptions import (
    AppBaseException,
    app_exception_handler,
    unhandled_exception_handler,
)
from app.db.chat_history_store import delete_expired_chat_turns
from app.db.pgvector_store import close_db_pool, init_vector_db
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.channels.registry import initialize_adapters
from app.channels.telegram.client import close_telegram_client
from app.channels.zalo.client import close_zalo_client

logger = logging.getLogger(__name__)


async def _chat_history_retention_loop() -> None:
    while True:
        try:
            deleted_count = await delete_expired_chat_turns(
                settings.CHAT_HISTORY_RETENTION_DAYS
            )
            logger.info(
                "Chat history retention cleanup completed deleted=%s",
                deleted_count,
            )
        except Exception as exc:
            error_code = getattr(exc, "sqlstate", None) or type(exc).__name__
            logger.warning(
                "Chat history retention cleanup failed error_code=%s",
                error_code,
            )
        await asyncio.sleep(settings.CHAT_HISTORY_CLEANUP_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_profile()
    initialize_adapters()
    # Khởi tạo extension & pool kết nối pgvector khi server khởi động
    await init_vector_db()
    await init_redis()
    retention_task = asyncio.create_task(_chat_history_retention_loop())
    try:
        yield
    finally:
        retention_task.cancel()
        with suppress(asyncio.CancelledError):
            await retention_task
        # Đóng pool kết nối sạch sẽ khi server tắt
        await close_telegram_client()
        await close_zalo_client()
        await close_db_pool()
        await close_redis()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Backend API cho hệ thống Trợ lý Tư vấn Y tế & Thường thức Sức khỏe",
    lifespan=lifespan,
)

# 1. Cấu hình CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 2. Middleware tự động đo thời gian xử lý mỗi HTTP Request
@app.middleware("http")
async def add_process_time_header(request: Request, call_next):
    start_time = time.time()
    response = await call_next(request)
    process_time = round((time.time() - start_time) * 1000, 2)  # Tính theo ms
    response.headers["X-Process-Time-Ms"] = str(process_time)
    return response


# 3. Đăng ký Exception Handlers tập trung
app.add_exception_handler(AppBaseException, app_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


# 4. Endpoint kiểm tra sức khỏe server (Health Check)
@app.get("/health", tags=["System"], summary="Kiểm tra trạng thái hoạt động")
async def health_check():
    return {
        "status": "healthy",
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION,
    }


# 5. Gắn toàn bộ nhánh API v1
app.include_router(api_router, prefix="/api/v1")