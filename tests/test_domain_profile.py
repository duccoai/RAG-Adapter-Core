import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from pydantic import ValidationError

from app.core.config import settings
from app.domain import profile as profile_module

_DOMAIN_SPECIFIC_TERMS = (
    "y tế",
    "phụng vụ",
    "kỹ thuật",
    "cấp cứu",
    "liều dùng",
    "bệnh nhân",
)


@pytest.fixture
def profile_config(tmp_path, monkeypatch):
    config_root = tmp_path / "config"
    profile_root = config_root / "domains"
    profile_dir = profile_root / "test"
    profile_dir.mkdir(parents=True)
    defaults_dir = config_root / "defaults"
    defaults_dir.mkdir()
    (defaults_dir / "scope_limits.yaml").write_text(
        yaml.safe_dump(
            {
                "list_notice": "Default notice",
                "default_top_k": 5,
                "truncation_margin": 0.05,
            }
        ),
        encoding="utf-8",
    )
    profile_path = profile_dir / "profile.yaml"
    prompt_path = profile_dir / "system.md"
    profile_data = {
        "name": "test",
        "display_name": "Test",
        "vector_table": "test_documents",
        "prompt_file": "system.md",
        "emergency": {"keywords": ["urgent"], "message": "Help", "source": "Source"},
        "messages": {
            "no_context": "No context",
            "default_citation_source": "Source",
            "retrieval_deadline_exceeded": "Deadline exceeded",
            "retrieval_timeout": "Retrieval timed out ({timeout:.1f}s)",
            "disclaimer": "Disclaimer",
        },
        "labels": {
            "sources": "Sources",
            "context": "Context",
            "question": "Question",
            "history": "History",
        },
        "answer_schema": {"extra_field": {"type": "string"}},
    }

    def write_profile(**updates):
        data = {**profile_data, **updates}
        profile_path.write_text(yaml.safe_dump(data), encoding="utf-8")

    prompt_path.write_text("System prompt", encoding="utf-8")
    write_profile()
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "test")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(profile_root))
    profile_module.get_profile.cache_clear()
    yield profile_path, prompt_path, write_profile
    profile_module.get_profile.cache_clear()


@pytest.fixture
def default_domain_profile(monkeypatch):
    from app.domain import schema_factory

    def clear_profile_caches():
        profile_module.get_profile.cache_clear()
        schema_factory.get_answer_model.cache_clear()
        schema_factory.get_response_model.cache_clear()

    clear_profile_caches()
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    monkeypatch.setattr(
        settings,
        "DOMAIN_PROFILE_DIR",
        str(Path(__file__).resolve().parents[1] / "config" / "domains"),
    )
    try:
        yield
    finally:
        clear_profile_caches()


def test_get_profile_reads_prompt_and_caches(profile_config):
    profile = profile_module.get_profile()

    assert profile.system_instruction == "System prompt"
    assert profile.ingest.heading_pattern is None
    assert profile.channel_fields == []
    assert profile.citation == profile_module.CitationConfig()
    assert profile.scope_limits is None
    assert profile_module.get_profile() is profile


def test_get_profile_reads_scope_limits(profile_config):
    _, _, write_profile = profile_config
    write_profile(scope_limits={})

    profile = profile_module.get_profile()

    assert profile.scope_limits.default_top_k == 5
    assert profile.scope_limits.list_notice == "Default notice"
    assert profile.scope_limits.truncation_margin == 0.05


def test_profile_scope_limits_override_shared_defaults(profile_config):
    _, _, write_profile = profile_config
    write_profile(
        scope_limits={
            "list_notice": "Profile notice",
            "default_top_k": 8,
            "truncation_margin": 0.1,
        }
    )

    profile = profile_module.get_profile()

    assert profile.scope_limits.list_notice == "Profile notice"
    assert profile.scope_limits.default_top_k == 8
    assert profile.scope_limits.truncation_margin == 0.1


@pytest.mark.parametrize(
    "scope_limits",
    [
        {
            "default_top_k": 0,
        },
        {
            "list_topk": 5,
        },
        {
            "truncation_margin": 0,
        },
        {
            "truncation_margin": 1.01,
        },
    ],
)
def test_get_profile_rejects_invalid_scope_limits(profile_config, scope_limits):
    _, _, write_profile = profile_config
    write_profile(scope_limits=scope_limits)

    with pytest.raises(ValidationError):
        profile_module.get_profile()


def test_get_profile_reads_source_dir_from_each_profile(profile_config, monkeypatch):
    profile_path, _, _ = profile_config
    first_data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    first_data["ingest"] = {"source_dir": "data/first-profile"}
    profile_path.write_text(yaml.safe_dump(first_data), encoding="utf-8")

    second_profile_dir = profile_path.parent.parent / "second"
    second_profile_dir.mkdir()
    (second_profile_dir / "system.md").write_text("Second prompt", encoding="utf-8")
    second_data = {
        **first_data,
        "name": "second",
        "prompt_file": "system.md",
        "ingest": {"source_dir": "data/second-profile"},
    }
    (second_profile_dir / "profile.yaml").write_text(
        yaml.safe_dump(second_data),
        encoding="utf-8",
    )

    first_profile = profile_module.get_profile()
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "second")
    profile_module.get_profile.cache_clear()
    second_profile = profile_module.get_profile()

    assert first_profile.ingest.source_dir == "data/first-profile"
    assert second_profile.ingest.source_dir == "data/second-profile"


def test_get_profile_reads_channel_fields(profile_config):
    _, _, write_profile = profile_config
    write_profile(
        channel_fields=[{"field": "extra_field", "label": "Extra field:"}]
    )

    profile = profile_module.get_profile()

    assert profile.channel_fields == [
        profile_module.ChannelField(field="extra_field", label="Extra field:")
    ]


def test_get_profile_rejects_channel_fields_missing_from_answer_schema(profile_config):
    _, _, write_profile = profile_config
    write_profile(
        channel_fields=[{"field": "missing_field", "label": "Missing field:"}]
    )

    with pytest.raises(RuntimeError, match="missing from answer_schema: missing_field"):
        profile_module.get_profile()


def test_get_profile_requires_existing_profile_directory(profile_config, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(tmp_path / "missing"))

    with pytest.raises(RuntimeError, match="directory does not exist"):
        profile_module.get_profile()


def test_get_profile_rejects_unknown_domain_profile(profile_config, monkeypatch):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "missing")

    with pytest.raises(RuntimeError, match="profile file does not exist"):
        profile_module.get_profile()


def test_get_profile_rejects_missing_prompt_file_setting(profile_config):
    profile_path, _, _ = profile_config
    profile_data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    profile_data.pop("prompt_file")
    profile_path.write_text(yaml.safe_dump(profile_data), encoding="utf-8")

    with pytest.raises(RuntimeError, match="missing or empty prompt_file"):
        profile_module.get_profile()


@pytest.mark.parametrize("prompt_content", ["", "  \n"])
def test_get_profile_rejects_empty_prompt(profile_config, prompt_content):
    _, prompt_path, _ = profile_config
    prompt_path.write_text(prompt_content, encoding="utf-8")

    with pytest.raises(RuntimeError, match="prompt file is empty"):
        profile_module.get_profile()


def test_get_profile_rejects_missing_prompt_file(profile_config):
    profile_path, _, write_profile = profile_config
    write_profile(prompt_file="missing.md")

    with pytest.raises(RuntimeError, match="prompt file does not exist"):
        profile_module.get_profile()


def test_get_profile_warns_when_emergency_keywords_are_empty(
    profile_config, caplog
):
    profile_path, _, write_profile = profile_config
    profile_data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    profile_data["emergency"]["keywords"] = []
    profile_path.write_text(yaml.safe_dump(profile_data), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=profile_module.__name__):
        profile_module.get_profile()

    assert "has no emergency keywords" in caplog.text
    assert any(
        record.levelno == logging.WARNING
        and "has no emergency keywords" in record.message
        for record in caplog.records
    )


def test_default_profile_loads_neutral_configuration(default_domain_profile):
    profile = profile_module.get_profile()

    assert profile.name == "default"
    assert profile.retrieval.similarity_threshold == 0.55
    assert profile.emergency.keywords == []
    assert profile.answer_schema == {}
    assert profile.scope_limits is not None
    assert "cùng ngôn ngữ với câu hỏi" in profile.system_instruction
    assert "văn bản thuần" in profile.system_instruction
    assert profile.system_instruction.strip()
    profile_text = (
        profile.system_instruction
        + profile.messages.no_context
        + profile.messages.disclaimer
    ).casefold()
    assert not any(term in profile_text for term in _DOMAIN_SPECIFIC_TERMS)


def test_default_profile_answers_from_context_with_mocked_llm(
    default_domain_profile,
    monkeypatch,
):
    from app.domain.schema_factory import get_answer_model
    from app.services import rag_engine

    matches = [
        {
            "content": "Đoạn văn nêu thông tin được hỏi.",
            "similarity": 0.9,
            "metadata": {"source": "document.txt"},
        }
    ]
    answer = get_answer_model()(
        answer="Thông tin này được nêu trong đoạn tài liệu được cung cấp.",
        sources=["document.txt"],
        urgency_flag=False,
    )
    mock_llm = AsyncMock(return_value=MagicMock(parsed=answer, text=None))
    monkeypatch.setattr(
        rag_engine,
        "retrieve_contexts",
        AsyncMock(return_value=matches),
    )
    monkeypatch.setattr(
        rag_engine.client.aio.models,
        "generate_content",
        mock_llm,
    )

    result = asyncio.run(
        rag_engine.answer_query("Thông tin nào được nêu?", similarity_threshold=0.55)
    )

    assert result.answer == answer.answer
    assert result.sources == ["document.txt"]
    assert mock_llm.await_args.kwargs["config"].system_instruction == (
        profile_module.get_profile().system_instruction
    )
    assert (
        "Đoạn văn nêu thông tin được hỏi."
        in mock_llm.await_args.kwargs["contents"]
    )
    assert not any(
        term in result.answer.casefold() for term in _DOMAIN_SPECIFIC_TERMS
    )


def test_liturgy_profile_loads_requested_configuration(monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "liturgy")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(domain_root))
    profile_module.get_profile.cache_clear()
    try:
        profile = profile_module.get_profile()
    finally:
        profile_module.get_profile.cache_clear()

    assert profile.name == "liturgy"
    assert profile.vector_table == "liturgy_documents"
    assert profile.default_category == "gio_le_tphcm"
    assert profile.ingest.model_dump() == {
        "source_dir": "data/raw_pdfs/liturgy",
        "chunk_size": 1500,
        "chunk_overlap": 100,
        "header_levels": 4,
        "heading_pattern": r"^(?:\d+\.\d+\.\d+ Cụm .+|Nhà thờ .+)$",
    }
    assert profile.emergency.keywords == []
    assert profile.answer_schema == {}
    assert profile.channel_fields == []
    assert profile.scope_limits == profile_module.ScopeLimitsConfig(
        list_notice="Tôi chỉ truy xuất được một số kết quả liên quan; thông tin có thể chưa đầy đủ.",
        default_top_k=5,
    )
    assert profile.citation == profile_module.CitationConfig(
        document_label="Tài liệu tổng hợp (cập nhật 04/12/2026)",
        document_url=(
            "https://github.com/duccoai/RAG-Adapter-Core/blob/"
            "2ed4913822ca9aca0fc145c957448fe7e842e0e9/"
            "data/raw_pdfs/liturgy/tra_cuu_phung_vu_tphcm.pdf"
        ),
    )
    assert "24 giờ (HH:MM)" in profile.system_instruction
    assert "Thứ Bảy sau 16:00" in profile.system_instruction
    assert profile.system_instruction.strip()
    assert "phụng vụ" in profile.system_instruction.lower()
    assert "y tế" not in profile.system_instruction.lower()


def test_medical_disclaimer_is_not_an_answer_schema_field(monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "medical")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(domain_root))
    profile_module.get_profile.cache_clear()
    try:
        profile = profile_module.get_profile()
    finally:
        profile_module.get_profile.cache_clear()

    assert set(profile.answer_schema) == {"recommended_dosage"}
    assert profile.citation == profile_module.CitationConfig()


@pytest.mark.parametrize("reserved_field", ["answer", "sources", "urgency_flag", "notices"])
def test_default_profile_loads_successfully_from_disk(monkeypatch):
    domain_root = Path(__file__).resolve().parents[1] / "config" / "domains"
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(domain_root))
    profile_module.get_profile.cache_clear()
    try:
        profile = profile_module.get_profile()
    finally:
        profile_module.get_profile.cache_clear()

    assert profile.name == "default"
    assert profile.display_name == "Trợ lý tài liệu"
    assert profile.vector_table == "default_documents"
    assert profile.system_instruction.strip()
    assert "tài liệu" in profile.system_instruction.lower()



def test_get_profile_rejects_core_answer_fields(profile_config, reserved_field):
    profile_path, _, write_profile = profile_config
    profile_data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    profile_data["answer_schema"] = {reserved_field: {"type": "string"}}
    profile_path.write_text(yaml.safe_dump(profile_data), encoding="utf-8")

    with pytest.raises(RuntimeError, match="reserved core field"):
        profile_module.get_profile()
