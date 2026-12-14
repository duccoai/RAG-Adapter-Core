import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.db import pgvector_store
from app.domain import schema_factory
from app.domain.registry import clear_profile_cache, domain_context, get_profile
from app.services import chat_memory
from scripts import ingest_pdfs

DOMAIN_ROOT = Path(__file__).resolve().parents[1] / "config" / "domains"


@pytest.fixture
def repo_domains(monkeypatch):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(DOMAIN_ROOT))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", None)
    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", None)
    clear_profile_cache()
    schema_factory.clear_model_caches()
    yield
    clear_profile_cache()
    schema_factory.clear_model_caches()


class _AsyncContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _RecordingConnection:
    def __init__(self):
        self.statements = []

    def transaction(self):
        return _AsyncContext()

    async def execute(self, sql, *args):
        self.statements.append(("execute", sql, args))

    async def fetch(self, sql, *params):
        self.statements.append(("fetch", sql, params))
        return []


class _RecordingPool:
    def __init__(self, connection):
        self.connection = connection

    def acquire(self):
        connection = self.connection

        class _Acquire(_AsyncContext):
            async def __aenter__(self):
                return connection

        return _Acquire()


# --- (a) hai miền có chunk khác nhau không lẫn khi truy xuất ---------------------


def test_retrieval_reads_only_the_active_domain_table(repo_domains, monkeypatch):
    connection = _RecordingConnection()

    async def fake_pool():
        return _RecordingPool(connection)

    monkeypatch.setattr(pgvector_store, "get_db_pool", fake_pool)

    async def search(domain):
        with domain_context(domain):
            return await pgvector_store.search_similar_vectors(
                [0.1, 0.2, 0.3], top_k=3, similarity_threshold=0.5
            )

    asyncio.run(search("medical"))
    asyncio.run(search("liturgy"))

    queries = [s for s in connection.statements if s[0] == "fetch"]
    medical_sql, medical_params = queries[0][1], queries[0][2]
    liturgy_sql, liturgy_params = queries[1][1], queries[1][2]
    assert "medical_documents" in medical_sql
    assert "liturgy_documents" not in medical_sql
    assert "liturgy_documents" in liturgy_sql
    assert medical_params[2] == "medical"
    assert liturgy_params[2] == "liturgy"


def test_written_chunks_are_tagged_with_their_domain(repo_domains):
    chunks = [{"content": "x", "metadata": {"source": "a.pdf", "chunk_index": 0}}]
    embeddings = [[0.0, 0.1]]

    with domain_context("liturgy"):
        liturgy_records = pgvector_store._build_chunk_records(chunks, embeddings)
    with domain_context("medical"):
        medical_records = pgvector_store._build_chunk_records(chunks, embeddings)

    assert liturgy_records[0][4] == "liturgy"
    assert medical_records[0][4] == "medical"


# --- Ingest: miền đích không phụ thuộc DOMAIN_PROFILE -------------------------------


@pytest.mark.asyncio
async def test_ingest_writes_to_requested_domain_not_env_default(
    repo_domains, monkeypatch, tmp_path
):
    (tmp_path / "phu_vu.pdf").write_bytes(b"%PDF-1.4")
    captured_tables = []

    async def fake_init():
        captured_tables.append(settings.vector_table_name)

    async def fake_replace(source, chunks):
        captured_tables.append(settings.vector_table_name)
        return 0, len(chunks)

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

    results = await ingest_pdfs.run_ingestion_pipeline(pdf_dir=tmp_path, domain="liturgy")

    assert [r.status for r in results] == ["success"]
    assert captured_tables == ["liturgy_documents", "liturgy_documents"]
    assert get_profile().name == "default"
