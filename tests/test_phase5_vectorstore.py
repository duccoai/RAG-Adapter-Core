from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from google.genai import errors as genai_errors
from app.core.config import settings
from app.db import pgvector_store
from app.db.pgvector_store import (
    _get_table_and_indexes,
    insert_chunks_with_embeddings,
    close_db_pool,
    get_db_pool,
    init_vector_db,
    search_similar_vectors,
)
from tenacity import wait_fixed
from app.services import embedding as embedding_service
from app.services.embedding import embed_documents, set_genai_client
from app.services.rag_engine import (
    ingest_document_chunks,
    retrieve_contexts,
)


def test_get_table_and_indexes_uses_configured_table_name(monkeypatch):
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", "liturgy_documents")

    assert _get_table_and_indexes() == (
        "liturgy_documents",
        "idx_liturgy_documents_chunk_key",
        "idx_liturgy_documents_embedding_hnsw",
    )


def test_get_table_and_indexes_rejects_overlong_index_name(monkeypatch):
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", "a" * 63)

    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        _get_table_and_indexes()


@pytest.mark.asyncio
async def test_vectorstore_sql_uses_configured_table_and_indexes(monkeypatch):
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", "liturgy_documents")
    monkeypatch.setattr(
        pgvector_store,
        "get_profile",
        lambda: SimpleNamespace(name="liturgy"),
    )

    raw_connection = MagicMock()
    raw_connection.execute = AsyncMock()
    raw_connection.close = AsyncMock()

    connection = MagicMock()
    connection.execute = AsyncMock()
    connection.executemany = AsyncMock()
    connection.fetch = AsyncMock(return_value=[])
    connection.transaction.return_value.__aenter__ = AsyncMock(return_value=None)
    connection.transaction.return_value.__aexit__ = AsyncMock(return_value=False)

    connection_context = MagicMock()
    connection_context.__aenter__ = AsyncMock(return_value=connection)
    connection_context.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = connection_context

    monkeypatch.setattr(
        pgvector_store.asyncpg,
        "connect",
        AsyncMock(return_value=raw_connection),
    )
    monkeypatch.setattr(
        pgvector_store,
        "get_db_pool",
        AsyncMock(return_value=pool),
    )

    await init_vector_db()
    await insert_chunks_with_embeddings(
        [{"content": "text", "metadata": {"source": "sample.pdf", "chunk_index": 0}}],
        [[0.1]],
    )
    await search_similar_vectors([0.1], category_filter="test")

    executed_sql = [call.args[0] for call in connection.execute.await_args_list]
    insert_sql = connection.executemany.await_args.args[0]
    select_sql = connection.fetch.await_args.args[0]

    assert any("CREATE TABLE IF NOT EXISTS liturgy_documents" in sql for sql in executed_sql)
    assert any("domain TEXT NOT NULL DEFAULT 'default'" in sql for sql in executed_sql)
    assert any(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_liturgy_documents_chunk_key" in sql
        and "ON liturgy_documents" in sql
        for sql in executed_sql
    )
    assert any(
        "CREATE INDEX IF NOT EXISTS idx_liturgy_documents_embedding_hnsw" in sql
        and "ON liturgy_documents" in sql
        for sql in executed_sql
    )
    assert any(
        "ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT 'default'" in sql
        for sql in executed_sql
    )
    assert any(
        "CREATE INDEX IF NOT EXISTS idx_liturgy_documents_domain" in sql
        and "ON liturgy_documents (domain)" in sql
        for sql in executed_sql
    )
    assert "INSERT INTO liturgy_documents" in insert_sql
    assert "domain" in insert_sql
    assert connection.executemany.await_args.args[1][0][-1] == "liturgy"
    assert "FROM liturgy_documents" in select_sql
    assert "domain = $3" in select_sql
    assert "metadata->>'category' = $4" in select_sql
    assert connection.fetch.await_args.args[1:] == (
        [0.1],
        0.5,
        "liturgy",
        "test",
        3,
    )


@pytest.mark.asyncio
async def test_embedding_batching_and_retry_unit(monkeypatch):
    """Unit Test: Kiểm tra chia batch 64, chạy song song và tự động retry khi gặp lỗi 429"""
    # Bỏ chờ thật (pacing + backoff) để test chạy nhanh; logic chờ được kiểm thử riêng ở production code
    monkeypatch.setattr(settings, "EMBEDDING_BATCH_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(embedding_service, "_BATCH_WAIT", wait_fixed(0))
    call_counter = 0

    async def fake_embed_content(model, contents, config):
        nonlocal call_counter
        call_counter += 1
        # Giả lập lần gọi đầu tiên bị Rate Limit 429
        if call_counter == 1:
            raise genai_errors.APIError(
                code=429, response_json={"error": {"message": "Rate limit exceeded"}}
            )
        items = [contents] if isinstance(contents, str) else contents
        return SimpleNamespace(
            embeddings=[
                SimpleNamespace(values=[0.1] * settings.EMBEDDING_DIMENSIONS)
                for _ in items
            ]
        )

    mock_client = MagicMock()
    mock_client.aio.models.embed_content = AsyncMock(side_effect=fake_embed_content)
    set_genai_client(mock_client)

    try:
        # 130 đoạn văn bản với batch_size=64 -> phải chia thành 3 batch (64 + 64 + 2)
        texts = [f"Đoạn tài liệu y khoa số {i}" for i in range(130)]
        vectors = await embed_documents(texts)

        assert len(vectors) == 130
        assert len(vectors[0]) == settings.EMBEDDING_DIMENSIONS
        # 3 batch + 1 lần retry do lỗi 429 ở batch đầu = 4 lần gọi API
        assert call_counter == 4
    finally:
        # Reset lại client thật cho các bài test tiếp theo
        set_genai_client(None)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rag_ingest_and_retrieve_integration():
    """Integration Test: Kiểm tra luồng điều phối rag_engine -> embedding -> pgvector"""
    set_genai_client(None)  # Đảm bảo dùng Gemini Client thật
    try:
        await init_vector_db()

        # Dọn dữ liệu mẫu cũ để test chạy lại nhiều lần không trùng lặp
        pool = await get_db_pool()
        table_name, _, _ = _get_table_and_indexes()
        async with pool.acquire() as conn:
            await conn.execute(
                f"DELETE FROM {table_name} WHERE metadata->>'source' IN ('duoc_thu_2026.pdf', 'huong_dan_dieu_tri.pdf');"
            )

        sample_chunks = [
            {
                "content": "Paracetamol (Acetaminophen) là thuốc hạ sốt, giảm đau phổ biến. Liều dùng trẻ em 10-15mg/kg mỗi 4-6 giờ.",
                "metadata": {
                    "category": "dược lý",
                    "source": "duoc_thu_2026.pdf",
                    "chunk_index": 0,
                },
            },
            {
                "content": "Triệu chứng cúm A bao gồm sốt cao đột ngột, ho khô, đau họng, đau cơ và mệt mỏi kéo dài.",
                "metadata": {
                    "category": "bệnh học",
                    "source": "huong_dan_dieu_tri.pdf",
                    "chunk_index": 0,
                },
            },
        ]

        # 1. Nạp dữ liệu thông qua tầng điều phối rag_engine
        inserted = await ingest_document_chunks(sample_chunks)
        assert inserted == 2

        # 2. Truy xuất dữ liệu thông qua tầng điều phối rag_engine kèm bộ lọc category
        results = await retrieve_contexts(
            query="Liều dùng paracetamol cho trẻ em bị sốt",
            top_k=1,
            category_filter="dược lý",
        )
        assert len(results) == 1
        assert "Paracetamol" in results[0]["content"]
        assert results[0]["similarity"] > 0.60

        print(f"\n✅ Phase 5 Senior Architecture Test Passed! Similarity: {results[0]['similarity']}")
    finally:
        await close_db_pool()