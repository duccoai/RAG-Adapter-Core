from unittest.mock import AsyncMock, Mock

import pytest

from app.core.config import settings
from app.db import pgvector_store
from app.domain.profile import get_profile
from app.domain.registry import clear_profile_cache
from scripts import ingest_pdfs


@pytest.fixture
def default_profile_env(monkeypatch):
    """Đặt profile `default` và xóa cache để get_profile() đọc lại config/domains/default."""
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", None)
    clear_profile_cache()
    yield
    clear_profile_cache()


def test_database_override_changes_only_database_name(monkeypatch):
    monkeypatch.setattr(settings, "POSTGRES_SERVER", "db")
    monkeypatch.setattr(settings, "POSTGRES_DB", "rag_db")

    ingest_pdfs.apply_database_override("scratch_db")

    assert settings.POSTGRES_SERVER == "db"
    assert settings.POSTGRES_DB == "scratch_db"


def test_database_override_rejects_main_database(monkeypatch):
    monkeypatch.setattr(settings, "POSTGRES_DB", "rag_db")

    with pytest.raises(ValueError, match="khác database mặc định"):
        ingest_pdfs.apply_database_override("RAG_DB")

    assert settings.POSTGRES_DB == "rag_db"


def test_ingest_and_app_share_the_same_dsn(monkeypatch):
    """Ingest và app phải đi qua cùng một DSN, nên cùng host/port/database."""
    monkeypatch.setattr(settings, "POSTGRES_SERVER", "db")
    monkeypatch.setattr(settings, "POSTGRES_PORT", 5432)
    monkeypatch.setattr(settings, "POSTGRES_DB", "rag_db")

    dsn = pgvector_store._get_asyncpg_dsn()

    assert dsn.startswith("postgresql://")
    assert dsn.endswith("@db:5432/rag_db")
    assert "db:5432/rag_db" in ingest_pdfs.describe_ingest_target()
    assert "localhost" not in dsn


def test_default_profile_resolves_default_documents_table(default_profile_env):
    assert settings.vector_table_name == "default_documents"
    table_name, _, _ = pgvector_store._get_table_and_indexes()
    assert table_name == "default_documents"


@pytest.mark.asyncio
async def test_default_profile_creates_table_before_first_write(
    tmp_path, monkeypatch, default_profile_env
):
    """Máy sạch chạy ingest với profile default: bảng được tạo trước khi ghi, không còn UndefinedTableError."""
    (tmp_path / "guide.pdf").write_bytes(b"%PDF-1.4")
    calls: list[str] = []

    async def fake_init():
        calls.append("init")

    async def fake_replace(source, chunks):
        calls.append("write")
        return 0, len(chunks)

    monkeypatch.setattr(ingest_pdfs, "RAW_PDF_DIR", tmp_path)
    monkeypatch.setattr(ingest_pdfs, "init_vector_db", fake_init)
    monkeypatch.setattr(ingest_pdfs, "close_db_pool", AsyncMock())
    monkeypatch.setattr(ingest_pdfs, "retrieve_contexts", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        ingest_pdfs,
        "extract_and_chunk_pdf",
        lambda path, **_: [
            {"content": "Nội dung", "metadata": {"source": path.name, "chunk_index": 0}}
        ],
    )
    monkeypatch.setattr(ingest_pdfs, "replace_document_source", fake_replace)

    results = await ingest_pdfs.run_ingestion_pipeline()

    assert [r.status for r in results] == ["success"]
    assert calls == ["init", "write"]
