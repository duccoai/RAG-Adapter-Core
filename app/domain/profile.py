# app/domain/profile.py
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
import yaml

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

    list_notice: str = Field(min_length=1)
    default_top_k: int = Field(gt=0, strict=True)
    truncation_margin: float = Field(default=0.05, gt=0, le=1)

    @field_validator("list_notice")
    @classmethod
    def require_nonempty_message(cls, message: str) -> str:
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
    system_instruction: str
    emergency: EmergencyConfig
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    messages: MessagesConfig
    labels: LabelsConfig
    citation: CitationConfig = Field(default_factory=CitationConfig)
    scope_limits: ScopeLimitsConfig | None = None
    answer_schema: dict[str, dict]
    channel_fields: list[ChannelField] = Field(default_factory=list)


DEFAULT_RETRIEVAL_TOP_K = 3


def retrieval_top_k(profile: DomainProfile) -> int:
    """Return the default retrieval limit configured for the active profile."""
    if profile.scope_limits is None:
        return DEFAULT_RETRIEVAL_TOP_K
    return profile.scope_limits.default_top_k


def _load_scope_limits_defaults(profile_root: Path) -> dict:
    defaults_path = profile_root.parent / "defaults" / "scope_limits.yaml"
    try:
        with defaults_path.open(encoding="utf-8") as defaults_file:
            defaults = yaml.safe_load(defaults_file)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"Scope limits defaults file does not exist: {defaults_path}"
        ) from exc

    if not isinstance(defaults, dict):
        raise RuntimeError(
            f"Scope limits defaults must contain a YAML mapping: {defaults_path}"
        )
    return defaults


def _load_profile(name: str, profile_root: Path) -> DomainProfile:
    """Load a named domain profile, raising on invalid configuration."""
    if not profile_root.is_dir():
        raise RuntimeError(
            f"Domain profile directory does not exist: {profile_root}"
        )

    profile_dir = profile_root / name
    profile_path = profile_dir / "profile.yaml"
    try:
        with profile_path.open(encoding="utf-8") as profile_file:
            profile_data = yaml.safe_load(profile_file)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Domain profile file does not exist: {profile_path}") from exc

    if not isinstance(profile_data, dict):
        raise RuntimeError(f"Domain profile must contain a YAML mapping: {profile_path}")

    scope_limits = profile_data.get("scope_limits")
    if scope_limits is not None:
        if not isinstance(scope_limits, dict):
            raise RuntimeError(
                f"Domain scope_limits must contain a YAML mapping: {profile_path}"
            )
        profile_data["scope_limits"] = {
            **_load_scope_limits_defaults(profile_root),
            **scope_limits,
        }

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


def get_profile(name: str | None = None) -> DomainProfile:
    """Return the active domain profile through the domain registry."""
    from app.domain.registry import get_profile as registry_get_profile

    return registry_get_profile(name)