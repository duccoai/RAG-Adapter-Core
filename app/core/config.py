import json
import re
from typing import Annotated, Any

from pydantic import Field, SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def validate_sql_identifier(name: str) -> str:
    if not isinstance(name, str) or re.fullmatch(
        r"[a-z_][a-z0-9_]{0,62}", name
    ) is None:
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


class Settings(BaseSettings):
    PROJECT_NAME_OVERRIDE: str | None = Field(
        default=None,
        validation_alias="PROJECT_NAME",
        exclude=True,
    )
    VERSION: str = '1.0.0'
    ENVIRONMENT: str = 'development'
    DOMAIN_PROFILE: str = "default"
    DOMAIN_PROFILE_DIR: str = "config/domains"
    CORS_ORIGINS: list[str] = Field(default_factory=list, description="Allowed browser origins")
    
    # API Keys
    GEMINI_API_KEY: SecretStr = Field(..., description="API Key Google AI Studio cho Gemini (định dạng AQ.)")
    CHAT_API_KEY: SecretStr | None = Field(default=None, description="API key for authenticating chat API requests")
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    LLM_MODELS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
        ]
    )
    QUERY_REWRITE_ENABLED: bool = False
    QUERY_REWRITE_TIMEOUT_S: float = Field(default=6.0, gt=0)
    QUERY_REWRITE_MODEL: str = ""
    CONTEXT_WINDOW_MINUTES: int = Field(default=30, gt=0)
    CONTEXT_MAX_TURNS: int = Field(default=10, gt=0)
    EMBEDDING_DIMENSIONS: int = 768        # Chuẩn Matryoshka tối ưu HNSW (< 2000d)
    EMBEDDING_BATCH_SIZE: int = 64         # Số chunks tối đa mỗi request API (50-100 để tránh 429)
    EMBEDDING_MAX_CONCURRENCY: int = 1     # Số batch chạy song song (1 = tuần tự, tránh dồn request)
    EMBEDDING_BATCH_INTERVAL_SECONDS: float = 12.0  # Khoảng cách tối thiểu giữa 2 request nạp tài liệu (Free Tier nên 10-15s)
    EMBEDDING_BATCH_MAX_RETRIES: int = 5   # Số lần retry tối đa cho mỗi batch khi gặp 429/5xx
    EMBEDDING_QUERY_TIMEOUT: float = 5.0   # Timeout chặt cho luồng chat realtime Zalo
    EMBEDDING_BATCH_TIMEOUT: float = 20.0  # Timeout cho mỗi batch nạp tài liệu nền
    GEMINI_REQUEST_TIMEOUT: float = 30.0   # Timeout cho mỗi lần gọi model Gemini
    ANSWER_TOTAL_TIMEOUT: float = 100.0    # Deadline tổng: truy xuất + tối đa 3 lần gọi model
    SIMILARITY_THRESHOLD: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Ghi đè ngưỡng cosine similarity; không set thì dùng retrieval.similarity_threshold của domain profile",
    )

    # Database Configuration fields read from .env
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = Field(..., description="PostgreSQL password (required)")
    POSTGRES_DB: str = "rag_db"
    VECTOR_TABLE_NAME: str | None = None
    CHAT_HISTORY_RETENTION_DAYS: int = Field(default=30, gt=0)
    CHAT_HISTORY_CLEANUP_INTERVAL_SECONDS: int = Field(default=86400, gt=0)

    @field_validator("VECTOR_TABLE_NAME")
    @classmethod
    def validate_vector_table_name(cls, value: str | None) -> str | None:
        if value is not None:
            return validate_sql_identifier(value)
        return value

    # Redis Configuration
    REDIS_URL: str = 'redis://localhost:6379/0'
    REDIS_KEY_PREFIX: str = "medrag"           # Tiền tố mọi khóa, tránh đụng khóa của dự án khác
    REDIS_SOCKET_TIMEOUT: float = 2.0          # Timeout kết nối và thao tác Redis (giây)
    REDIS_MEMORY_MAX_CHARS: int = 500          # Cắt mỗi nội dung lịch sử để không phình prompt
    REDIS_CACHE_TTL_SECONDS: int = 3600        # Cache câu trả lời sống 1 giờ
    INBOUND_QUEUE_RETRY_DELAY_SECONDS: float = 180.0  # PEL idle trước khi worker khác reclaim
    INBOUND_MESSAGE_TIMEOUT_SECONDS: float = 120.0
    INBOUND_QUEUE_MAX_ATTEMPTS: int = 3
    INBOUND_JOB_STATE_TTL_SECONDS: int = 604800  # Giữ trạng thái inbound trong 7 ngày
    INBOUND_STREAM_MAXLEN: int = Field(default=10000, gt=0)

    @computed_field
    @property
    def PROJECT_NAME(self) -> str:
        if self.PROJECT_NAME_OVERRIDE is not None:
            return self.PROJECT_NAME_OVERRIDE

        from app.domain.profile import get_profile

        return get_profile().display_name

    @property
    def vector_table_name(self) -> str:
        if self.VECTOR_TABLE_NAME is not None:
            return self.VECTOR_TABLE_NAME

        from app.domain.profile import get_profile

        return validate_sql_identifier(get_profile().vector_table)

    @field_validator("LLM_MODELS", mode="before")
    @classmethod
    def parse_llm_models(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value

        value = value.strip()
        if value.startswith("["):
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [
                    model.strip() if isinstance(model, str) else model
                    for model in parsed
                ]
            return parsed

        return [model.strip() for model in value.split(",") if model.strip()]

    # Zalo OA
    ZALO_APP_ID: str | None = Field(default=None, description="App ID trên Zalo for Developers")
    ZALO_APP_SECRET: SecretStr | None = Field(default=None, description="App Secret, dùng để refresh token và xác minh chữ ký webhook [XÁC MINH]")
    ZALO_OA_SECRET_KEY: SecretStr | None = Field(default=None, description="Secret key của OA, dùng xác minh chữ ký webhook [XÁC MINH]")
    ZALO_OA_ACCESS_TOKEN: SecretStr | None = Field(default=None, description="Access token ban đầu của OA, chỉ dùng để bootstrap")
    ZALO_OA_REFRESH_TOKEN: SecretStr | None = Field(default=None, description="Refresh token ban đầu của OA, chỉ dùng để bootstrap")
    ZALO_API_BASE_URL: str = "https://openapi.zalo.me"      # [XÁC MINH] phiên bản API gửi tin
    ZALO_OAUTH_BASE_URL: str = "https://oauth.zaloapp.com"  # [XÁC MINH] endpoint refresh token
    ZALO_REQUEST_TIMEOUT: float = 5.0                       # Timeout mỗi lệnh gọi Zalo OpenAPI (giây)
    ZALO_REPLY_MAX_CHARS: int = 2000                        # Độ dài tối đa mỗi tin nhắn gửi đi [XÁC MINH]
    ZALO_EVENT_DEDUP_TTL_SECONDS: int = 3600                # Thời gian nhớ msg_id đã xử lý
    ZALO_TOKEN_REFRESH_LEEWAY_SECONDS: int = 300            # Làm mới trước khi token hết hạn 5 phút
    ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS: int = 300       # Chống replay theo timestamp sự kiện [XÁC MINH]

    # Telegram Bot
    TELEGRAM_ENABLED: bool = False
    TELEGRAM_BOT_TOKEN: SecretStr | None = Field(default=None, description="Token từ @BotFather")
    TELEGRAM_WEBHOOK_SECRET: SecretStr | None = Field(default=None, description="Chuỗi 1-256 ký tự [A-Za-z0-9_-], khớp với secret_token khi setWebhook")
    TELEGRAM_API_BASE_URL: str = "https://api.telegram.org"
    TELEGRAM_REQUEST_TIMEOUT: float = 5.0
    TELEGRAM_REPLY_MAX_CHARS: int = 4000        # Dưới 4096 để chừa khoảng trống khi đếm ký tự
    TELEGRAM_EVENT_DEDUP_TTL_SECONDS: int = 3600



    @computed_field
    @property
    def DATABASE_URL(self) -> str:
        """Computed async database URL for SQLAlchemy / asyncpg with safe fallback."""
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    # Redis Configuration
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()

    