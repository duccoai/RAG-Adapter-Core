import shutil
from pathlib import Path

import pytest

from app.core.config import Settings, settings
from app.domain import profile as profile_module
from app.domain.registry import clear_profile_cache
from scripts import new_domain


@pytest.fixture
def temporary_project(tmp_path, monkeypatch):
    repository_root = Path(__file__).resolve().parents[1]
    project_root = tmp_path
    domains_dir = project_root / "config" / "domains"
    domains_dir.mkdir(parents=True)
    shutil.copytree(
        repository_root / "config" / "domains" / "default",
        domains_dir / "default",
    )
    defaults_dir = project_root / "config" / "defaults"
    defaults_dir.mkdir()
    shutil.copy2(
        repository_root / "config" / "defaults" / "scope_limits.yaml",
        defaults_dir / "scope_limits.yaml",
    )
    prompts_dir = project_root / "prompts"
    prompts_dir.mkdir()
    shutil.copy2(repository_root / "prompts" / "system.md", prompts_dir / "system.md")
    monkeypatch.setattr(new_domain, "PROJECT_ROOT", project_root)
    return project_root, domains_dir


def _use_answers(monkeypatch, answers):
    iterator = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(iterator))


def _load_created_profile(monkeypatch, project_root, name):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", name)
    monkeypatch.setattr(
        settings,
        "DOMAIN_PROFILE_DIR",
        str(project_root / "config" / "domains"),
    )
    clear_profile_cache()
    try:
        profile = profile_module.get_profile()
        runtime_settings = Settings(
            _env_file=None,
            GEMINI_API_KEY="test",
            POSTGRES_PASSWORD="test",
            DOMAIN_PROFILE=name,
            DOMAIN_PROFILE_DIR=str(project_root / "config" / "domains"),
        )
        assert runtime_settings.vector_table_name == profile.vector_table
        return profile
    finally:
        clear_profile_cache()


def test_create_domain_uses_default_strings_and_loads_configuration(
    temporary_project,
    monkeypatch,
    capsys,
):
    project_root, domains_dir = temporary_project
    name = "knowledge"
    _use_answers(monkeypatch, ["", "", "", "", "không"])

    result = new_domain.main([name])
    output = capsys.readouterr().out
    assert result == 0
    assert "Bỏ PDF vào data/raw_pdfs/knowledge/" in output
    assert "python scripts/ingest_pdfs.py" in output
    assert "DOMAIN_PROFILE=knowledge" in output

    profile = _load_created_profile(monkeypatch, project_root, name)

    assert (domains_dir / name).is_dir()
    assert profile.name == name
    assert profile.display_name == "Trợ lý tài liệu"
    assert profile.messages.no_context
    assert profile.messages.disclaimer
    assert profile.emergency.keywords == []
    assert profile.scope_limits is None
    assert profile.vector_table == "knowledge_documents"
    assert profile.system_instruction
    assert (domains_dir / name / "prompts" / "system.md").is_file()
    assert (project_root / "data" / "raw_pdfs" / name).is_dir()


def test_create_domain_configures_optional_emergency_and_scope_limits(
    temporary_project,
    monkeypatch,
):
    project_root, _ = temporary_project
    name = "urgent"
    _use_answers(
        monkeypatch,
        [
            "Trợ lý khẩn cấp",
            "Không có dữ liệu.",
            "Thông tin tham khảo.",
            "cấp cứu, nguy hiểm",
            "Liên hệ cơ sở phù hợp.",
            "Tài liệu hướng dẫn",
            "có",
        ],
    )

    new_domain.create_domain(name)
    profile = _load_created_profile(monkeypatch, project_root, name)

    assert profile.emergency.keywords == ["cấp cứu", "nguy hiểm"]
    assert profile.emergency.message == "Liên hệ cơ sở phù hợp."
    assert profile.emergency.source == "Tài liệu hướng dẫn"
    assert profile.scope_limits is not None
    assert profile.scope_limits.default_top_k > 0


def test_long_valid_name_produces_valid_vector_table_and_indexes(
    temporary_project,
    monkeypatch,
):
    project_root, _ = temporary_project
    name = "1" + "long-domain_" * 8
    new_domain.create_domain(name, input_fn=lambda _prompt: "")

    profile = _load_created_profile(monkeypatch, project_root, name)
    from app.db.pgvector_store import _get_table_and_indexes

    table_name, chunk_key_index, hnsw_index = _get_table_and_indexes()

    assert len(profile.vector_table) <= new_domain.MAX_VECTOR_TABLE_LENGTH
    assert table_name == profile.vector_table
    assert len(chunk_key_index) <= new_domain.SQL_IDENTIFIER_MAX_LENGTH
    assert len(hnsw_index) <= new_domain.SQL_IDENTIFIER_MAX_LENGTH


@pytest.mark.parametrize("name", ["Upper", "has space", "bad.name", ""])
def test_create_domain_rejects_invalid_names(temporary_project, name):
    with pytest.raises(ValueError, match="Tên miền"):
        new_domain.create_domain(name, input_fn=lambda _prompt: "")


def test_create_domain_rejects_existing_directory(temporary_project):
    _, domains_dir = temporary_project
    (domains_dir / "already_there").mkdir()

    with pytest.raises(FileExistsError, match="đã tồn tại"):
        new_domain.create_domain("already_there", input_fn=lambda _prompt: "")
