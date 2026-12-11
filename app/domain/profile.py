# app/domain/profile.py
from functools import lru_cache
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
import yaml

from app.core.config import settings

logger = logging.getLogger(__name__)
_CORE_ANSWER_FIELDS = {"answer", "sources", "urgency_flag", "notices"}


class EmergencyConfig(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    message: str | None = None
    source: str | None = None

    @model_validator(mode="after")
    def require_message_and_source_for_keywords(self):
        if self.keywords and (self.message is None or self.source is None):
            raise ValueError("Emergency message and source are required when keywords are set")
        return self


class IngestConfig(BaseModel):
    source_dir: str = "data/raw_pdfs"
    chunk_size: int = 600
    chunk_overlap: int = 100
    header_levels: int = 3
    heading_pattern: str | None = None


class RetrievalConfig(BaseModel):
    similarity_threshold: float = Field(default=0.50, ge=0.0, le=1.0)


class MessagesConfig(BaseModel):
    no_context: str
    default_citation_source: str
    retrieval_deadline_exceeded: str
    retrieval_timeout: str
    disclaimer: str
    min_answer_chars: int = 10


class LabelsConfig(BaseModel):
    sources: str
    context: str
    question: str
    history: str


class CitationConfig(BaseModel):
    document_label: str | None = None
    document_url: str | None = None


class ScopeLimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count_patterns: list[str] = Field(
        default_factory=lambda: [
            "bao nhiêu",
            "tổng số",
            "số lượng",
            "có tất cả",
            "how many",
            "total number",
        ],
        min_length=1,
    )
    list_notice: str = Field(
        default="Tôi chỉ truy xuất được một số kết quả liên quan; thông tin có thể chưa đầy đủ.",
        min_length=1,
    )
    count_refusal_message: str = Field(
        default=(
            "Tôi không thể đếm chính xác trên toàn bộ tài liệu từ các kết quả "
            "truy xuất. Vui lòng thu hẹp phạm vi câu hỏi để tra cứu cụ thể hơn."
        ),
        min_length=1,
    )
    default_top_k: int = Field(default=5, gt=0, strict=True)

    @field_validator("count_patterns")
    @classmethod
    def require_nonempty_patterns(cls, patterns: list[str]) -> list[str]:
        if any(not pattern.strip() for pattern in patterns):
            raise ValueError("Scope limit patterns must not be empty")
        return patterns

    @field_validator("list_notice", "count_refusal_message")
    @classmethod
    def require_nonempty_messages(cls, message: str) -> str:
        if not message.strip():
            raise ValueError("Scope limit messages must not be empty")
        return message


class ChannelField(BaseModel):
    field: str
    label: str


class DomainProfile(BaseModel):
    name: str
    display_name: str
    vector_table: str
    default_category: str | None = None
    system_instruction: str           # Đã đọc từ prompt_file khi load
    emergency: EmergencyConfig
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    messages: MessagesConfig
    labels: LabelsConfig
    citation: CitationConfig = Field(default_factory=CitationConfig)
    # None: profile không khai báo scope_limits, quy tắc phạm vi (đếm, thông báo liệt kê) tắt.
    scope_limits: ScopeLimitsConfig | None = None
    answer_schema: dict[str, dict]    # Spec trường bổ sung, dùng bởi schema_factory
    channel_fields: list[ChannelField] = Field(default_factory=list)


DEFAULT_RETRIEVAL_TOP_K = 3


def retrieval_top_k(profile: DomainProfile) -> int:
    """Top-k truy xuất mặc định: profile bật scope_limits dùng default_top_k, profile khác giữ 3."""
    if profile.scope_limits is None:
        return DEFAULT_RETRIEVAL_TOP_K
    return profile.scope_limits.default_top_k


@lru_cache(maxsize=1)
def get_profile() -> DomainProfile:
    """Đọc profile theo settings.DOMAIN_PROFILE từ settings.DOMAIN_PROFILE_DIR. Lỗi cấu hình -> raise khi khởi động."""
    profile_root = Path(settings.DOMAIN_PROFILE_DIR)
    if not profile_root.is_dir():
        raise RuntimeError(
            f"Domain profile directory does not exist: {profile_root}"
        )

    profile_dir = profile_root / settings.DOMAIN_PROFILE
    profile_path = profile_dir / "profile.yaml"
    try:
        with profile_path.open(encoding="utf-8") as profile_file:
            profile_data = yaml.safe_load(profile_file)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Domain profile file does not exist: {profile_path}") from exc

    if not isinstance(profile_data, dict):
        raise RuntimeError(f"Domain profile must contain a YAML mapping: {profile_path}")

    prompt_file = profile_data.get("prompt_file")
    if not isinstance(prompt_file, str) or not prompt_file.strip():
        raise RuntimeError(f"Domain profile has a missing or empty prompt_file: {profile_path}")

    prompt_path = profile_dir / prompt_file
    try:
        system_instruction = prompt_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RuntimeError(f"Domain prompt file does not exist: {prompt_path}") from exc
    if not system_instruction.strip():
        raise RuntimeError(f"Domain prompt file is empty: {prompt_path}")

    profile_data["system_instruction"] = system_instruction
    profile_data.pop("prompt_file")
    profile = DomainProfile.model_validate(profile_data)

    missing_channel_fields = {
        item.field for item in profile.channel_fields
        if item.field not in profile.answer_schema
    }
    if missing_channel_fields:
        names = ", ".join(sorted(missing_channel_fields))
        raise RuntimeError(
            f"Domain channel_fields reference fields missing from answer_schema: {names}"
        )

    duplicates = _CORE_ANSWER_FIELDS.intersection(profile.answer_schema)
    if duplicates:
        names = ", ".join(sorted(duplicates))
        raise RuntimeError(
            f"Domain answer_schema contains reserved core field(s): {names}"
        )

    if not profile.emergency.keywords:
        logger.warning(
            "Domain profile '%s' has no emergency keywords.",
            profile.name,
        )

    return profile