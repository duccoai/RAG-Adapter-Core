import logging
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.core.config import settings
from app.domain import profile as profile_module


@pytest.fixture
def profile_config(tmp_path, monkeypatch):
    profile_root = tmp_path / "domains"
    profile_dir = profile_root / "test"
    profile_dir.mkdir(parents=True)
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
def example_domain_profile(monkeypatch):
    from app.domain import schema_factory

    def clear_profile_caches():
        profile_module.get_profile.cache_clear()
        schema_factory.get_answer_model.cache_clear()
        schema_factory.get_response_model.cache_clear()

    clear_profile_caches()
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "_example")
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
    scope_limits = {
        "listing_patterns": ["liệt kê", "danh sách"],
        "count_patterns": ["bao nhiêu"],
        "listing_notice": "Danh sách có thể chưa đầy đủ.",
        "count_refusal_message": "Không thể đếm; hãy hỏi theo khu vực.",
        "list_top_k": 5,
    }
    write_profile(scope_limits=scope_limits)

    profile = profile_module.get_profile()

    assert profile.scope_limits == profile_module.ScopeLimitsConfig(**scope_limits)


@pytest.mark.parametrize(
    "scope_limits",
    [
        {
            "listing_patterns": [],
            "count_patterns": ["bao nhiêu"],
            "listing_notice": "Danh sách có thể chưa đầy đủ.",
            "count_refusal_message": "Không thể đếm; hãy hỏi theo khu vực.",
        },
        {
            "listing_patterns": ["liệt kê"],
            "count_patterns": ["bao nhiêu"],
            "listing_notice": "Danh sách có thể chưa đầy đủ.",
            "count_refusal_message": "Không thể đếm; hãy hỏi theo khu vực.",
            "list_top_k": 0,
        },
        {
            "listing_patterns": [" "],
            "count_patterns": ["bao nhiêu"],
            "listing_notice": "Danh sách có thể chưa đầy đủ.",
            "count_refusal_message": "Không thể đếm; hãy hỏi theo khu vực.",
        },
        {
            "listing_patterns": ["liệt kê"],
            "count_patterns": ["bao nhiêu"],
            "listing_notice": "Danh sách có thể chưa đầy đủ.",
            "count_refusal_message": "Không thể đếm; hãy hỏi theo khu vực.",
            "list_topk": 5,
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


def test_example_profile_guardrail_uses_domain_emergency_config(example_domain_profile):
    from app.services.rag_engine import check_input_guardrail

    profile = profile_module.get_profile()

    result = check_input_guardrail("Tôi vừa bị mất dữ liệu trên máy.")

    assert result is not None
    assert result.answer == profile.emergency.message
    assert result.sources == [profile.emergency.source]
    assert result.urgency_flag is True
    assert check_input_guardrail("Người dùng đang bị co giật.") is None


def test_example_profile_channel_formatting_uses_configured_label(
    example_domain_profile,
):
    from app.channels.formatting import result_to_text
    from app.domain.schema_factory import get_answer_model

    result = get_answer_model()(
        answer="The requested service is available again.",
        priority_level="high",
    )

    assert "Mức độ ưu tiên: high" in result_to_text(result)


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
        listing_patterns=[
            "liệt kê",
            "danh sách",
            "những nhà thờ nào",
            "các nhà thờ",
        ],
        count_patterns=["bao nhiêu", "có bao nhiêu", "đếm số"],
        listing_notice=(
            "Mình chỉ tra cứu được một số kết quả gần nhất trong tài liệu, "
            "danh sách có thể chưa đầy đủ."
        ),
        count_refusal_message=(
            "Mình không thể đếm chính xác trên toàn bộ tài liệu. "
            "Bạn vui lòng hỏi theo từng khu vực để mình tra cứu cụ thể hơn."
        ),
        list_top_k=5,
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
def test_get_profile_rejects_core_answer_fields(profile_config, reserved_field):
    profile_path, _, write_profile = profile_config
    profile_data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    profile_data["answer_schema"] = {reserved_field: {"type": "string"}}
    profile_path.write_text(yaml.safe_dump(profile_data), encoding="utf-8")

    with pytest.raises(RuntimeError, match="reserved core field"):
        profile_module.get_profile()
