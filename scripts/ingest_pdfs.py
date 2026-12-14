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
from app.domain.registry import domain_context, list_domains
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
RAW_ROOT = PROJECT_ROOT / "data" / "raw_pdfs"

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


@dataclass(frozen=True)
class IngestTarget:
    """Một miền cần nạp và thư mục PDF tương ứng"""
    domain: str
    source_dir: Path


@dataclass(frozen=True)
class DomainSummary:
    """Tổng hợp kết quả nạp của một miền"""
    domain: str
    files: int
    succeeded: int
    failed: int
    chunks: int
    vectors: int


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


def _default_source_dir(domain: str) -> Path:
    """Thư mục PDF mặc định của miền, lấy từ profile.ingest.source_dir của chính miền đó."""
    with domain_context(domain) as profile:
        source = Path(profile.ingest.source_dir)
    return source if source.is_absolute() else PROJECT_ROOT / source


def build_ingest_targets(
    *,
    domain: str | None,
    source_dir: Path | None,
    run_all: bool,
    available_domains: list[str],
    raw_root: Path,
) -> list[IngestTarget]:
    """Quyết định miền và thư mục nạp từ tham số CLI; không đọc biến môi trường DOMAIN_PROFILE.

    - --all: mọi thư mục con của raw_root có domain profile cùng tên.
    - --domain: nạp miền đó; thư mục mặc định là profile.ingest.source_dir.
    - chỉ --source-dir: miền suy ra từ tên thư mục chứa PDF.
    """
    if run_all:
        if domain is not None or source_dir is not None:
            raise ValueError("--all không dùng chung với --domain hoặc --source-dir.")
        targets: list[IngestTarget] = []
        if raw_root.is_dir():
            for folder in sorted(path for path in raw_root.iterdir() if path.is_dir()):
                if folder.name in available_domains:
                    targets.append(IngestTarget(domain=folder.name, source_dir=folder))
                else:
                    print(f"⚠️ Bỏ qua {folder.name}: không có domain profile tương ứng.")
        if not targets:
            raise ValueError("Không tìm thấy thư mục PDF nào có domain profile tương ứng.")
        return targets

    resolved_domain = domain
    if resolved_domain is None:
        if source_dir is None:
            raise ValueError("Cần --domain, --source-dir data/raw_pdfs/<tên>, hoặc --all.")
        resolved_domain = source_dir.name
    if resolved_domain not in available_domains:
        available = ", ".join(available_domains) or "(không có)"
        raise ValueError(
            f"Miền không hợp lệ: {resolved_domain}. Miền có sẵn: {available}."
        )
    if source_dir is None:
        source_dir = _default_source_dir(resolved_domain)
    return [IngestTarget(domain=resolved_domain, source_dir=source_dir)]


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


def summarize_domain(domain: str, results: list[FileIngestResult]) -> DomainSummary:
    return DomainSummary(
        domain=domain,
        files=len(results),
        succeeded=sum(r.status == "success" for r in results),
        failed=sum(r.status == "failed" for r in results),
        chunks=sum(r.chunks for r in results),
        vectors=sum(r.inserted for r in results),
    )


def _print_domain_summary(summaries: list[DomainSummary]) -> None:
    """In bảng tóm tắt từng miền: số file, số chunk và số vector đã ghi"""
    labels = ("Miền", "Số file", "Thành công", "Thất bại", "Số chunk", "Vectors ghi")
    rows = [
        (
            s.domain,
            str(s.files),
            str(s.succeeded),
            str(s.failed),
            str(s.chunks),
            str(s.vectors),
        )
        for s in summaries
    ]
    widths = [
        max(len(labels[index]), *(len(row[index]) for row in rows))
        for index in range(len(labels))
    ]
    border = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    print("\n📊 TÓM TẮT THEO MIỀN")
    print(border)
    print("| " + " | ".join(label.ljust(widths[i]) for i, label in enumerate(labels)) + " |")
    print(border)
    for row in rows:
        print("| " + " | ".join(value.ljust(widths[i]) for i, value in enumerate(row)) + " |")
    print(border)


async def _run_ingestion_for_active_domain(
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


async def run_ingestion_pipeline(
    default_category: str | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strict: bool = False,
    pdf_dir: Path | None = None,
    domain: str | None = None,
) -> list[FileIngestResult]:
    """Nạp PDF của một miền. domain=None giữ hành vi cũ: dùng miền đang active trong context."""
    if domain is None:
        return await _run_ingestion_for_active_domain(
            default_category=default_category,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            strict=strict,
            pdf_dir=pdf_dir,
        )
    with domain_context(domain):
        return await _run_ingestion_for_active_domain(
            default_category=default_category,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            strict=strict,
            pdf_dir=pdf_dir,
        )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Nạp PDF vào PostgreSQL/pgvector theo domain profile.")
    parser.add_argument("--domain", help="Tên domain profile cần nạp (thư mục PDF mặc định là profile.ingest.source_dir).")
    parser.add_argument(
        "--all",
        action="store_true",
        dest="run_all",
        help="Nạp mọi thư mục con của data/raw_pdfs có domain profile cùng tên.",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="Thư mục chứa PDF của miền; nếu không có --domain thì tên thư mục này là tên miền.",
    )
    parser.add_argument("--database", help="Tên database PostgreSQL cần nạp.")
    parser.add_argument("--category", help="Category gắn cho các PDF (mặc định lấy từ domain profile).")
    parser.add_argument("--chunk-size", type=int)
    parser.add_argument("--chunk-overlap", type=int)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Dừng ngay nếu tiêu đề h4 không khớp ingest.heading_pattern.",
    )
    args = parser.parse_args()
    if args.chunk_size is not None and args.chunk_size <= 0:
        parser.error("--chunk-size phải lớn hơn 0.")
    if args.chunk_overlap is not None and args.chunk_overlap < 0:
        parser.error("--chunk-overlap không được âm.")
    if (
        args.chunk_size is not None
        and args.chunk_overlap is not None
        and args.chunk_overlap >= args.chunk_size
    ):
        parser.error("--chunk-overlap phải nhỏ hơn --chunk-size.")
    try:
        apply_database_override(args.database)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        targets = build_ingest_targets(
            domain=args.domain,
            source_dir=args.source_dir,
            run_all=args.run_all,
            available_domains=list_domains(),
            raw_root=RAW_ROOT,
        )
    except ValueError as exc:
        parser.error(str(exc))

    summaries: list[DomainSummary] = []
    try:
        for target in targets:
            print(f"\n=== Miền {target.domain} | thư mục: {target.source_dir} ===")
            results = asyncio.run(
                run_ingestion_pipeline(
                    default_category=args.category,
                    chunk_size=args.chunk_size,
                    chunk_overlap=args.chunk_overlap,
                    strict=args.strict,
                    pdf_dir=target.source_dir,
                    domain=target.domain,
                )
            )
            summaries.append(summarize_domain(target.domain, results))
    except HeadingPatternMismatchError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    _print_domain_summary(summaries)
    # Trả mã thoát khác 0 nếu có file thất bại để CI/cron phát hiện được
    if any(s.failed for s in summaries):
        sys.exit(1)
