import argparse
import asyncio
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import settings
from app.db.pgvector_store import (
    close_db_pool,
    init_vector_db,
)
from app.domain.profile import IngestConfig, get_profile
from app.services.ingestion import (
    HeadingPatternMismatchError,
    extract_and_chunk_pdf,
)
from app.services.rag_engine import (
    replace_document_source,
    retrieve_contexts,
)

logger = logging.getLogger(__name__)

RAW_PDF_DIR: Path | None = None

FileStatus = Literal["success", "failed", "skipped"]
STATUS_LABELS: dict[str, str] = {"success": "thành công", "failed": "thất bại", "skipped": "bỏ qua"}
STATUS_ICONS: dict[str, str] = {"success": "✅", "failed": "❌", "skipped": "⚠️"}


@dataclass
class FileIngestResult:
    """Kết quả nạp của một file PDF, dùng để báo cáo cuối lượt chạy"""
    name: str
    status: FileStatus
    chunks: int = 0
    inserted: int = 0
    deleted: int = 0
    elapsed: float = 0.0
    error: str | None = None


def normalize_vietnamese_pdf_artifacts(text: str) -> str:
    """Sửa lỗi ký tự ƣ/Ƣ (U+01A3/U+01A2) thường gặp trong một số PDF tiếng Việt cũ."""
    return text.replace("ƣ", "ư").replace("Ƣ", "Ư")


def apply_database_override(database: str | None) -> None:
    """Chỉ đổi tên database đích; host/port giữ nguyên theo môi trường (.env hoặc compose).

    Không ép host về localhost: bên trong container `app`, localhost là chính container,
    không phải service `db`, nên sẽ ghi sang PostgreSQL khác với ứng dụng.
    """
    if not database:
        return
    if database.casefold() == settings.POSTGRES_DB.casefold():
        raise ValueError("--database phải khác database mặc định để tránh ghi đè DB chính.")
    settings.POSTGRES_DB = database


def describe_ingest_target() -> str:
    """Mô tả đích ghi thực tế (server/port/database/bảng) để đối chiếu với ứng dụng khi chẩn đoán."""
    return (
        f"{settings.POSTGRES_SERVER}:{settings.POSTGRES_PORT}/{settings.POSTGRES_DB} "
        f"(bảng {settings.vector_table_name})"
    )


async def _ingest_one_file(
    pdf_path: Path,
    default_category: str | None,
    chunk_size: int,
    chunk_overlap: int,
    strict: bool,
) -> FileIngestResult:
    """Nạp một file PDF. Lỗi được ném ra ngoài để vòng lặp chính ghi nhận và chạy tiếp file kế tiếp."""
    file_start = time.perf_counter()
    print(f"📄 Đang đọc & phân tách cấu trúc: {pdf_path.name}")

    chunks = extract_and_chunk_pdf(
        pdf_path,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        strict=strict,
    )
    if not chunks:
        print(f"   ⚠️ Không có chunk hợp lệ trong {pdf_path.name}, bỏ qua.\n")
        return FileIngestResult(name=pdf_path.name, status="skipped")

    # Chuẩn hóa lỗi font ƣ -> ư và gắn thêm category phục vụ lọc JSONB
    for item in chunks:
        item["content"] = normalize_vietnamese_pdf_artifacts(item["content"])
        item["metadata"]["category"] = default_category
        if "headers" in item["metadata"] and isinstance(item["metadata"]["headers"], dict):
            item["metadata"]["headers"] = {
                k: normalize_vietnamese_pdf_artifacts(v)
                for k, v in item["metadata"]["headers"].items()
            }

    print(f"   ⏳ Đang tạo Embedding 768d cho {len(chunks)} chunks...")
    # Embed trước, sau đó xóa bản cũ và ghi bản mới trong 1 transaction (lỗi giữa chừng thì giữ nguyên dữ liệu cũ)
    deleted, inserted = await replace_document_source(pdf_path.name, chunks)
    elapsed = round(time.perf_counter() - file_start, 2)

    if deleted > 0:
        print(f"   🧹 Đã thay thế {deleted} chunks cũ của file này.")
    print(f"   ✅ Hoàn tất nạp {inserted} vectors vào pgvector ({elapsed}s)\n")

    return FileIngestResult(
        name=pdf_path.name,
        status="success",
        chunks=len(chunks),
        inserted=inserted,
        deleted=deleted,
        elapsed=elapsed,
    )


def _print_report(results: list[FileIngestResult], total_time: float) -> None:
    """In báo cáo tổng hợp trạng thái từng file, số vector đã ghi và lý do các file thất bại"""
    success_count = sum(r.status == "success" for r in results)
    failed = [r for r in results if r.status == "failed"]
    skipped_count = sum(r.status == "skipped" for r in results)
    total_inserted = sum(r.inserted for r in results)

    print("=" * 65)
    print("📋 BÁO CÁO NẠP TÀI LIỆU")
    for r in results:
        print(
            f"   {STATUS_ICONS[r.status]} {r.name} | {STATUS_LABELS[r.status]} "
            f"| chunks: {r.chunks} | vectors ghi: {r.inserted} | thời gian: {r.elapsed}s"
        )
        if r.error:
            print(f"       Lý do: {r.error}")
    print("-" * 65)
    print(
        f"   Thành công: {success_count} | Thất bại: {len(failed)} | Bỏ qua: {skipped_count} "
        f"| Tổng vectors đã ghi: {total_inserted} | Tổng thời gian: {total_time}s"
    )
    if failed:
        print("   File cần nạp lại: " + ", ".join(r.name for r in failed))
        print("   Dữ liệu cũ của các file thất bại vẫn được giữ nguyên trong DB.")
    print("=" * 65)


async def run_ingestion_pipeline(
    default_category: str | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strict: bool = False,
    pdf_dir: Path | None = None,
) -> list[FileIngestResult]:
    profile = get_profile() if RAW_PDF_DIR is None or default_category is None else None
    if default_category is None:
        default_category = profile.default_category
    ingest_config = getattr(
        profile,
        "ingest",
        IngestConfig(source_dir=str(RAW_PDF_DIR or "data/raw_pdfs")),
    )
    source_dir = pdf_dir or RAW_PDF_DIR or Path(ingest_config.source_dir)
    chunk_size = ingest_config.chunk_size if chunk_size is None else chunk_size
    chunk_overlap = ingest_config.chunk_overlap if chunk_overlap is None else chunk_overlap

    if not source_dir.exists():
        print(f"❌ Không tìm thấy thư mục: {source_dir.resolve()}")
        return []

    pdf_files = sorted(source_dir.glob("*.pdf"))
    if not pdf_files:
        print(f"⚠️ Thư mục {source_dir} đang trống.")
        return []

    print(f"🚀 Khởi tạo Vector DB & chuẩn bị xử lý {len(pdf_files)} file PDF...")
    # init_vector_db đảm bảo extension, bảng và index của profile tồn tại trước khi ghi bất kỳ file nào
    await init_vector_db()
    print(f"🎯 Đích nạp: {describe_ingest_target()}\n")

    results: list[FileIngestResult] = []
    pipeline_start = time.perf_counter()

    try:
        for pdf_path in pdf_files:
            # Lỗi của một file chỉ ghi nhận trạng thái thất bại, không dừng các file còn lại
            try:
                result = await _ingest_one_file(
                    pdf_path,
                    default_category,
                    chunk_size,
                    chunk_overlap,
                    strict,
                )
            except HeadingPatternMismatchError:
                raise
            except Exception as exc:
                logger.exception("Nạp file %s thất bại", pdf_path.name)
                print(f"   ❌ Lỗi khi nạp {pdf_path.name}: {exc}. Chuyển sang file kế tiếp.\n")
                result = FileIngestResult(
                    name=pdf_path.name,
                    status="failed",
                    error=str(exc) or type(exc).__name__,
                )
            results.append(result)

        total_time = round(time.perf_counter() - pipeline_start, 2)
        _print_report(results, total_time)

        # Kiểm chứng ngay trên kho dữ liệu vừa nạp
        if any(r.inserted > 0 for r in results):
            sample_query = "Nội dung chính của tài liệu này là gì?"
            print(f"\n🔍 Test truy vấn thực tế: '{sample_query}'")
            matches = await retrieve_contexts(
                query=sample_query,
                top_k=2,
                similarity_threshold=0.5,
            )
            for idx, m in enumerate(matches, start=1):
                headers = m["metadata"].get("headers", {})
                section = " > ".join(headers.values()) if headers else m["metadata"].get("source")
                print(f"   [{idx}] Similarity: {m['similarity']} | Mục: {section}")
                print(f"       Trích đoạn: {m['content'][:160].replace(chr(10), ' ')}...")

    finally:
        await close_db_pool()

    return results


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Nạp PDF vào PostgreSQL/pgvector.")
    parser.add_argument("--database", help="Tên database PostgreSQL cần nạp.")
    parser.add_argument("--category", help="Category gắn cho các PDF (mặc định lấy từ domain profile).")
    parser.add_argument(
        "--source-dir",
        type=str,
        default=None,
        help="Thư mục chứa file PDF cần nạp (mặc định lấy từ profile.ingest.source_dir)",
    )
    parser.add_argument("--chunk-size", type=int)
    parser.add_argument("--chunk-overlap", type=int)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Dừng ngay nếu tiêu đề h4 không khớp ingest.heading_pattern.",
    )
    args = parser.parse_args()
    profile = get_profile()
    pdf_dir = Path(args.source_dir or profile.ingest.source_dir or RAW_PDF_DIR)
    ingest_config = profile.ingest
    chunk_size = (
        ingest_config.chunk_size if args.chunk_size is None else args.chunk_size
    )
    chunk_overlap = (
        ingest_config.chunk_overlap
        if args.chunk_overlap is None
        else args.chunk_overlap
    )
    if chunk_size <= 0:
        parser.error("--chunk-size phải lớn hơn 0.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        parser.error("--chunk-overlap phải từ 0 đến nhỏ hơn --chunk-size.")
    try:
        apply_database_override(args.database)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        run_results = asyncio.run(
            run_ingestion_pipeline(
                default_category=args.category,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                strict=args.strict,
                pdf_dir=pdf_dir,
            )
        )
    except HeadingPatternMismatchError as exc:
        logger.error("%s", exc)
        sys.exit(1)
    # Trả mã thoát khác 0 nếu có file thất bại để CI/cron phát hiện được
    if any(r.status == "failed" for r in run_results):
        sys.exit(1)
