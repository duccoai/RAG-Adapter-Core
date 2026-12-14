import json
import asyncpg
from pgvector.asyncpg import register_vector
from app.core.config import settings, validate_sql_identifier
from app.core.exceptions import AppBaseException
from app.domain.profile import get_profile

# TẦNG 1 - BIẾN DÙNG CHUNG CỦA LỚP LƯU TRỮ VECTOR
# Giữ 1 Connection Pool dùng chung cho toàn bộ thao tác DB để không phải mở/đóng kết nối liên tục
_pool: asyncpg.Pool | None = None


def _get_table_and_indexes() -> tuple[str, str, str]:
    table_name = validate_sql_identifier(settings.vector_table_name)
    chunk_key_idx = validate_sql_identifier(f"idx_{table_name}_chunk_key")
    hnsw_idx = validate_sql_identifier(f"idx_{table_name}_embedding_hnsw")
    return table_name, chunk_key_idx, hnsw_idx


# TẦNG 2 - QUẢN LÝ KẾT NỐI & POOL POSTGRESQL
# Hàm đổi chuỗi connection string từ dạng SQLAlchemy sang dạng DSN thuần mà asyncpg hiểu được
def _get_asyncpg_dsn() -> str:
    """Chuyển đổi URL chuẩn SQLAlchemy sang DSN thuần cho asyncpg"""
    return settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")


# Hàm lấy (hoặc tạo mới nếu chưa có) Connection Pool và gắn sẵn codec vector cho mỗi kết nối
async def get_db_pool() -> asyncpg.Pool:
    """Khởi tạo hoặc tái sử dụng Connection Pool đã đăng ký kiểu dữ liệu vector"""
    global _pool
    if _pool is None:
        # Mỗi kết nối mới mở trong pool sẽ chạy init_conn để đăng ký kiểu vector của pgvector
        async def init_conn(conn: asyncpg.Connection) -> None:
            await register_vector(conn)

        _pool = await asyncpg.create_pool(
            _get_asyncpg_dsn(),
            min_size=2,
            max_size=10,
            init=init_conn,
        )
    return _pool


# Hàm đóng toàn bộ pool khi tắt app/server hoặc kết thúc chạy test để giải phóng tài nguyên
async def close_db_pool() -> None:
    """Đóng Connection Pool khi tắt server hoặc kết thúc test"""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


# TẦNG 3 - KHỞI TẠO SCHEMA & INDEX TRONG VECTOR DB
# Hàm chuẩn bị môi trường DB lần đầu: bật extension vector, tạo bảng, thêm cột/index chống trùng và tạo index HNSW
async def init_vector_db() -> None:
    """Khởi tạo extension vector, bảng lưu trữ và chỉ mục HNSW"""
    table_name, chunk_key_idx, hnsw_idx = _get_table_and_indexes()
    domain_idx = validate_sql_identifier(f"idx_{table_name}_domain")

    # Mở 1 kết nối lẻ trước để tạo extension vector (tránh xung đột khi pool đăng ký kiểu vector)
    raw_conn = await asyncpg.connect(_get_asyncpg_dsn())
    try:
         await raw_conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    finally:
        await raw_conn.close()

    # Dùng pool để tạo bảng, khóa định danh chunk_key và chỉ mục tìm kiếm vector HNSW
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                id BIGSERIAL PRIMARY KEY,
                content TEXT NOT NULL,
                metadata JSONB NOT NULL,
                embedding vector({settings.EMBEDDING_DIMENSIONS}) NOT NULL,
                domain TEXT NOT NULL DEFAULT 'default'
            );
            """
        )

        await conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT 'default';"
        )
        await conn.execute(
            f"CREATE INDEX IF NOT EXISTS {domain_idx} ON {table_name} (domain);"
        )

        # chunk_key = "<source>:<chunk_index>" giúp chạy lại script upsert đúng bản ghi, không nhân đôi dữ liệu
        await conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS chunk_key TEXT;"
        )
        await conn.execute(
            f"""
            CREATE UNIQUE INDEX IF NOT EXISTS {chunk_key_idx}
            ON {table_name} (chunk_key);
            """
        )

        # Tạo chỉ mục HNSW dùng khoảng cách cosine (vector_cosine_ops) để tìm vector nhanh trên tập dữ liệu lớn
        await conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS {hnsw_idx}
            ON {table_name}
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64);
            """
        )


# TẦNG 4 - GHI / UPSERT DỮ LIỆU VECTOR VÀO DB (LUỒNG NẠP OFFLINE)
_UPSERT_CHUNK_SQL = """
    INSERT INTO {table_name} (content, metadata, embedding, chunk_key, domain)
    VALUES ($1, $2::jsonb, $3, $4, $5)
    ON CONFLICT (chunk_key) DO UPDATE SET
        content = EXCLUDED.content,
        metadata = EXCLUDED.metadata,
        embedding = EXCLUDED.embedding,
        domain = EXCLUDED.domain
"""


# Gom chunk + vector thành bản ghi đúng thứ tự cột của câu upsert
def _build_chunk_records(chunks: list[dict], embeddings: list[list[float]]) -> list[tuple]:
    """Chuyển chunks và vectors thành list tuple (content, metadata, embedding, chunk_key, domain)"""
    domain = get_profile().name
    return [
        (
            item["content"],
            json.dumps(item["metadata"], ensure_ascii=False),
            emb,  # Truyền trực tiếp list[float] nhờ đã register_vector ở init_conn
            f"{item['metadata']['source']}:{item['metadata']['chunk_index']}",
            domain,
        )
        for item, emb in zip(chunks, embeddings)
    ]


# Hàm nhận sẵn danh sách chunks và vector đã tính từ bên ngoài, chia lô ghi hàng loạt và upsert theo chunk_key
async def insert_chunks_with_embeddings(
    chunks: list[dict],
    embeddings: list[list[float]],
    db_batch_size: int = 200,
) -> int:
    """Lưu danh sách chunks kèm vector đã tính sẵn vào PostgreSQL bằng executemany"""
    if not chunks:
        return 0
    # Chặn sớm nếu số lượng chunk và vector bị lệch nhau để tránh ghép sai dữ liệu
    if len(chunks) != len(embeddings):
        raise AppBaseException(
            message=f"Số lượng chunks ({len(chunks)}) không khớp số lượng vectors ({len(embeddings)}).",
            status_code=400,
        )

    table_name, _, _ = _get_table_and_indexes()
    upsert_chunk_sql = _UPSERT_CHUNK_SQL.format(table_name=table_name)
    pool = await get_db_pool()
    inserted_count = 0

    # Chia nhỏ từng lô (mặc định 200 dòng) để ghi xuống Postgres gọn và ổn định
    for i in range(0, len(chunks), db_batch_size):
        chunk_slice = chunks[i : i + db_batch_size]
        emb_slice = embeddings[i : i + db_batch_size]

        records = _build_chunk_records(chunk_slice, emb_slice)

        # Mượn 1 kết nối từ pool và thực thi upsert: trùng chunk_key thì cập nhật lại nội dung/metadata/vector
        async with pool.acquire() as conn:
            await conn.executemany(upsert_chunk_sql, records)
        inserted_count += len(records)

    return inserted_count


# Hàm thay thế toàn bộ chunks của MỘT nguồn (file PDF) theo kiểu nguyên tử: xóa bản cũ + ghi bản mới trong cùng transaction
async def replace_source_chunks(
    source: str,
    chunks: list[dict],
    embeddings: list[list[float]],
    db_batch_size: int = 200,
) -> tuple[int, int]:
    """Trả về (số chunk cũ đã xóa, số chunk mới đã ghi). Nếu bất kỳ bước nào lỗi, transaction rollback và dữ liệu cũ được giữ nguyên."""
    if not chunks:
        # Không có chunk hợp lệ thì không đụng vào dữ liệu cũ của nguồn này
        return 0, 0
    if len(chunks) != len(embeddings):
        raise AppBaseException(
            message=f"Số lượng chunks ({len(chunks)}) không khớp số lượng vectors ({len(embeddings)}).",
            status_code=400,
        )
    # Chặn ghi nhầm chunk của nguồn khác vào phạm vi xóa của nguồn hiện tại
    if any(item["metadata"].get("source") != source for item in chunks):
        raise AppBaseException(
            message=f"Có chunk không thuộc nguồn '{source}', từ chối thay thế dữ liệu.",
            status_code=400,
        )

    # Chuẩn bị toàn bộ bản ghi trước khi mở transaction để lỗi dữ liệu xảy ra sớm, không ảnh hưởng DB
    records = _build_chunk_records(chunks, embeddings)
    table_name, _, _ = _get_table_and_indexes()
    upsert_chunk_sql = _UPSERT_CHUNK_SQL.format(table_name=table_name)
    domain = get_profile().name
    pool = await get_db_pool()

    async with pool.acquire() as conn:
        # Xóa và ghi cùng một connection, cùng một transaction: hoặc thành công toàn bộ, hoặc không thay đổi gì
        async with conn.transaction():
            delete_status = await conn.execute(
                f"DELETE FROM {table_name} WHERE metadata->>'source' = $1 AND domain = $2;",
                source,
                domain,
            )
            for i in range(0, len(records), db_batch_size):
                await conn.executemany(
                    upsert_chunk_sql, records[i : i + db_batch_size]
                )

    deleted_count = int(delete_status.split()[-1])
    return deleted_count, len(records)


# TẦNG 5 - TÌM KIẾM TƯƠNG ĐỒNG VECTOR (LUỒNG TRUY VẤN ONLINE)
# Hàm nhận vector câu hỏi đã embed sẵn, dò các đoạn tài liệu giống nhất trong pgvector (có lọc ngưỡng điểm & metadata)
async def search_similar_vectors(
    query_vector: list[float],
    top_k: int = 3,
    similarity_threshold: float = 0.5,
    category_filter: str | None = None,
) -> list[dict]:
    """Tìm top_k bản ghi gần nhất với query_vector sử dụng HNSW Index & bộ lọc JSONB"""
    table_name, _, _ = _get_table_and_indexes()
    pool = await get_db_pool()

    async with pool.acquire() as conn:
        # Mở transaction để lệnh SET LOCAL chỉ có hiệu lực cục bộ cho câu truy vấn bên dưới
        async with conn.transaction():
            # Tăng/giữ ef_search = 64 để cân bằng giữa tốc độ dò HNSW và độ chính xác recall
            await conn.execute("SET LOCAL hnsw.ef_search = 64;")

            # Toán tử <=> là cosine distance; 1 - khoảng cách sẽ ra điểm similarity (càng gần 1 càng giống)
            sql = """
                SELECT
                    id,
                    content,
                    metadata,
                    1 - (embedding <=> $1) AS similarity
                FROM {table_name}
                WHERE 1 - (embedding <=> $1) >= $2
                    AND domain = $3
            """.format(table_name=table_name)
            params: list = [
                query_vector,
                similarity_threshold,
                get_profile().name,
            ]  # Truyền trực tiếp list[float]

            # Nếu có lọc theo category trong JSONB metadata thì nối thêm điều kiện WHERE an toàn theo tham số
            if category_filter:
                sql += f" AND metadata->>'category' = ${len(params) + 1}"
                params.append(category_filter)

            sql += f" ORDER BY embedding <=> $1 LIMIT ${len(params) + 1};"
            params.append(top_k)

            rows = await conn.fetch(sql, *params)

    # Chuẩn hóa dữ liệu trả về thành list[dict] gọn gàng cho tầng trên dùng
    return [
        {
            "id": row["id"],
            "content": row["content"],
            "metadata": (
                row["metadata"]
                if isinstance(row["metadata"], dict)
                else json.loads(row["metadata"])
            ),
            "similarity": round(float(row["similarity"]), 4),
        }
        for row in rows
    ]