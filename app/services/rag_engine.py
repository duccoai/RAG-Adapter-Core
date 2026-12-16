import asyncio
from contextvars import ContextVar
import logging
import math
import re
import time
import unicodedata

import httpx
import httpx2
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    before_sleep_log,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import settings
from app.core.exceptions import (
    NonRetryableError,
    TransientServiceException,
)
from app.domain.profile import get_profile, retrieval_top_k
from app.domain.schema_factory import get_answer_model
from app.schemas.answer import AnswerBase
from app.db.pgvector_store import (
    insert_chunks_with_embeddings,
    replace_source_chunks,
    search_similar_vectors,
)
from app.services.embedding import embed_documents, embed_queries

logger = logging.getLogger(__name__)

# Cho phép đủ thời gian sinh JSON; vẫn giới hạn từng model trước khi fallback.
LLM_TIMEOUT_MS = int(settings.GEMINI_REQUEST_TIMEOUT * 1000)
LLM_TIMEOUT_S = settings.GEMINI_REQUEST_TIMEOUT

# Client Gemini (google-genai). Dùng client.aio để gọi bất đồng bộ, không block event loop của FastAPI
client = genai.Client(
    api_key=settings.GEMINI_API_KEY.get_secret_value(),
    http_options=types.HttpOptions(
        timeout=LLM_TIMEOUT_MS,
        retry_options=types.HttpRetryOptions(attempts=1),
    ),
)

# Danh sách model theo thứ tự ưu tiên: phần tử đầu là model chính, các phần tử sau là model dự phòng.
LLM_MODELS = settings.LLM_MODELS
RETRYABLE_STATUS_CODES = {503, 504}
MAX_MODEL_ATTEMPTS = 2
RETRY_BACKOFF_MAX_SECONDS = 0.5
QUERY_REWRITE_TIMEOUT_S = 6.0
MAX_REWRITTEN_QUERY_CHARS = 1000
FALLBACK_ANSWER_CHARS = 300
_last_rewrite_status: ContextVar[str | None] = ContextVar(
    "_last_rewrite_status", default=None
)

# Lớp bảo vệ 1: lọc từ khóa cấp cứu để trả cảnh báo ngay, không tốn token gọi AI
def check_input_guardrail(query: str) -> AnswerBase | None:
    """Chặn ngay các tình huống cấp cứu trước khi gọi LLM"""
    profile = get_profile()
    query_lower = query.lower()
    if any(keyword in query_lower for keyword in profile.emergency.keywords):
        # Cảnh báo cấp cứu chỉ kèm nguồn khi profile khai báo nguồn thật; không có thì để rỗng
        emergency_sources = [profile.emergency.source] if profile.emergency.source else []
        return get_answer_model()(
            answer=profile.emergency.message,
            sources=emergency_sources,
            urgency_flag=True,
        )
    return None


def _attach_retrieval_limit_notice(
    result: AnswerBase,
    *,
    notice: str,
) -> AnswerBase:
    if notice in result.answer:
        result.answer = result.answer.replace(notice, "").strip()
    result.notices = [notice]
    return result


# Gọi một model Gemini cụ thể và parse kết quả về AnswerBase.
# Lỗi APIError được ném nguyên để tầng gọi quyết định có fallback hay không.
async def _call_gemini(model: str, full_prompt: str) -> AnswerBase:
    answer_model = get_answer_model()
    response = await client.aio.models.generate_content(
        model=model,
        contents=full_prompt,
        config=types.GenerateContentConfig(
            system_instruction=get_profile().system_instruction,
            response_mime_type="application/json",
            response_schema=answer_model,
            thinking_config=types.ThinkingConfig(thinking_level="low"),
        ),
    )
    # Ưu tiên response.parsed (đã được SDK map sang Pydantic), fallback sang parse JSON thô
    parsed = response.parsed
    if isinstance(parsed, answer_model):
        return parsed
    if isinstance(parsed, BaseModel):
        parsed = parsed.model_dump()
    if isinstance(parsed, dict):
        try:
            return answer_model.model_validate(parsed)
        except ValidationError as exc:
            if not response.text:
                raise NonRetryableError(
                    "Gemini trả về nội dung không đúng schema."
                ) from exc
    if not response.text:
        raise NonRetryableError(
            "Gemini trả về nội dung rỗng hoặc không đúng schema."
        )
    try:
        return answer_model.model_validate_json(response.text)
    except ValidationError as exc:
        raise NonRetryableError(
            "Gemini trả về nội dung không đúng schema."
        ) from exc


def _is_retryable_gemini_error(exc: BaseException) -> bool:
    if isinstance(exc, errors.APIError):
        return exc.code in RETRYABLE_STATUS_CODES
    return isinstance(
        exc,
        (
            httpx.TransportError,
            httpx2.TransportError,
            asyncio.TimeoutError,
            TimeoutError,
            ConnectionError,
        ),
    )


async def _call_gemini_with_retry(
    model: str,
    full_prompt: str,
) -> AnswerBase:
    async for attempt in AsyncRetrying(
        retry=retry_if_exception(_is_retryable_gemini_error),
        stop=stop_after_attempt(MAX_MODEL_ATTEMPTS),
        wait=wait_random_exponential(
            multiplier=0.1,
            max=RETRY_BACKOFF_MAX_SECONDS,
        ),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    ):
        with attempt:
            return await asyncio.wait_for(
                _call_gemini(model, full_prompt),
                timeout=LLM_TIMEOUT_S,
            )
    raise RuntimeError("Gemini retry loop ended without a response.")


async def ingest_document_chunks(chunks: list[dict]) -> int:
    """Luồng Ingest (chạy ở Background Worker): embed + lưu pgvector theo từng batch để có tiến độ và không mất công khi lỗi"""
    if not chunks:
        return 0
    batch_size = settings.EMBEDDING_BATCH_SIZE
    total = len(chunks)
    total_batches = math.ceil(total / batch_size)
    inserted_total = 0
    logger.info("Bắt đầu nạp %d chunks thành %d batch (mỗi batch tối đa %d)", total, total_batches, batch_size)
    for batch_no, start in enumerate(range(0, total, batch_size), start=1):
        batch = chunks[start : start + batch_size]
        batch_started = time.perf_counter()
        vectors = await embed_documents([item["content"] for item in batch])
        # Upsert theo chunk_key "<source>:<chunk_index>" nên chạy lại không nhân đôi dữ liệu
        inserted = await insert_chunks_with_embeddings(chunks=batch, embeddings=vectors)
        inserted_total += inserted
        logger.info(
            "Batch %d/%d hoàn tất: upsert %d chunks trong %.1fs (tổng %d/%d)",
            batch_no, total_batches, inserted, time.perf_counter() - batch_started, inserted_total, total,
        )
    return inserted_total


async def replace_document_source(source: str, chunks: list[dict]) -> tuple[int, int]:
    """Luồng Ingest nguyên tử cho một file: embed TOÀN BỘ chunk trước, chỉ khi thành công mới xóa bản cũ và ghi bản mới trong 1 transaction.
    Trả về (số chunk cũ đã xóa, số chunk mới đã ghi). Nếu embedding lỗi, dữ liệu cũ của file không bị ảnh hưởng."""
    if not chunks:
        return 0, 0
    # Bước 1: embedding có thể lỗi/timeout -> raise ngay, chưa đụng tới DB
    vectors = await embed_documents([item["content"] for item in chunks])
    # Bước 2: xóa + ghi trong cùng một transaction
    return await replace_source_chunks(source=source, chunks=chunks, embeddings=vectors)


def resolve_similarity_threshold(similarity_threshold: float | None = None) -> float:
    """Thứ tự ưu tiên: tham số truyền vào -> SIMILARITY_THRESHOLD (môi trường) -> retrieval.similarity_threshold của domain profile."""
    if similarity_threshold is not None:
        return similarity_threshold
    if settings.SIMILARITY_THRESHOLD is not None:
        return settings.SIMILARITY_THRESHOLD
    return get_profile().retrieval.similarity_threshold


def _fallback_retrieval_query(query: str, history: list[dict[str, str]]) -> str:
    """Không viết lại được (không cần LLM): giữ lại thực thể/chủ đề chính từ lịch sử
    (lượt đầu + các lượt gần nhất trong giới hạn ký tự) ghép cùng câu hiện tại."""
    entries: list[tuple[str, str]] = []
    for item in history:
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        role = str(item.get("role", ""))
        text = content[:FALLBACK_ANSWER_CHARS] if role == "assistant" else content
        entries.append((role, text))

    if not entries:
        return query

    budget = MAX_REWRITTEN_QUERY_CHARS - len(query) - 1
    if budget <= 0:
        logger.warning("Câu hỏi hiện tại quá dài, không ghép thêm lịch sử fallback")
        return query

    user_indices = [i for i, (role, _) in enumerate(entries) if role == "user"]
    assistant_indices = [i for i, (role, _) in enumerate(entries) if role == "assistant"]
    priority: list[int] = []
    for candidate in (
        user_indices[-1:] + user_indices[:1] + assistant_indices[:1] + assistant_indices[-1:]
        + list(reversed(user_indices[1:-1]))
        + list(reversed(assistant_indices[1:-1]))
        + [i for i, (role, _) in enumerate(entries) if role not in {"user", "assistant"}]
    ):
        if candidate not in priority:
            priority.append(candidate)

    selected: list[int] = []
    used = 0
    for idx in priority:
        piece_len = len(entries[idx][1])
        extra = piece_len + (1 if selected else 0)
        if used + extra <= budget:
            selected.append(idx)
            used += extra

    if not selected:
        logger.warning("Lịch sử fallback vượt quá giới hạn, dùng câu hỏi hiện tại")
        return query

    selected.sort()
    combined = " ".join([*(entries[i][1] for i in selected), query])
    if combined == query:
        return query
    logger.info(
        "Kích hoạt fallback truy xuất: ghép lịch sử (turns=%d, chars=%d)",
        len(selected),
        len(combined),
    )
    return combined


def _last_assistant_focus(history: list[dict[str, str]] | None) -> str:
    """Trả về focus của lượt trợ lý gần nhất; rỗng nếu lượt đó không có focus."""
    for turn in reversed(history or []):
        if turn.get("role") == "assistant":
            return str(turn.get("focus") or "").strip()
    return ""


async def rewrite_query(
    query: str,
    history: list[dict[str, str]] | None,
    deadline: float | None = None,
) -> str:
    """Viết lại câu hỏi nối tiếp để truy xuất độc lập; lỗi thì dùng fallback ghép câu hỏi trước."""
    if not settings.QUERY_REWRITE_ENABLED:
        _last_rewrite_status.set("disabled")
        return _fallback_retrieval_query(query, history) if history else query
    if not history:
        _last_rewrite_status.set("unchanged")
        return query

    timeout = QUERY_REWRITE_TIMEOUT_S
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
    if timeout <= 0:
        logger.warning("Không đủ thời gian trong deadline để viết lại câu hỏi")
        _last_rewrite_status.set("timeout")
        return _fallback_retrieval_query(query, history)

    model = next(
        (name for name in reversed(LLM_MODELS) if "lite" in name.casefold()),
        LLM_MODELS[-1] if LLM_MODELS else None,
    )
    if model is None:
        logger.warning("Không có model LLM để viết lại câu hỏi")
        _last_rewrite_status.set("error")
        return _fallback_retrieval_query(query, history)

    focus = _last_assistant_focus(history)
    focus_line = f"Thực thể đang được nhắc tới: {focus}\n" if focus else ""
    prompt = (
        f"{_format_history(history)}"
        f"{focus_line}"
        f"Câu hỏi cuối cùng: {query}"
    )
    try:
        response = await asyncio.wait_for(
            client.aio.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=(
                        "Viết lại câu hỏi cuối cùng thành một câu hỏi độc lập. "
                        "Chỉ thay đại từ hoặc phần lược bỏ (đó, này, ấy, ở đây, trường hợp đó) "
                        "bằng tên thực thể hoặc chủ đề chính gần nhất trong lịch sử "
                        "(kể cả từ câu trả lời của Trợ lý). "
                        "Không tự thêm ràng buộc phụ từ các lượt cũ (như ngôn ngữ, định dạng, "
                        "chi tiết không được hỏi ở câu cuối); nếu câu cuối chỉ đổi một điều kiện "
                        "so với câu ngay trước (ví dụ đổi ngày hoặc đối tượng), giữ đúng ý hỏi "
                        "chính của câu ngay trước. "
                        "Giữ nguyên dấu tiếng Việt. Chỉ trả về duy nhất câu hỏi, "
                        "không giải thích hoặc thêm nội dung khác."
                    ),
                    temperature=0,
                    max_output_tokens=128,
                ),
            ),
            timeout=timeout,
        )
        rewritten_query = (response.text or "").strip()
    except (asyncio.TimeoutError, TimeoutError) as exc:
        logger.warning(
            "Hết thời gian viết lại câu hỏi (model=%s, error=%s): %s",
            model,
            type(exc).__name__,
            exc,
        )
        _last_rewrite_status.set("timeout")
        return _fallback_retrieval_query(query, history)
    except Exception as exc:
        logger.warning(
            "Không viết lại được câu hỏi (model=%s, error=%s, code=%s): %s",
            model,
            type(exc).__name__,
            getattr(exc, "code", None),
            exc,
        )
        _last_rewrite_status.set("error")
        return _fallback_retrieval_query(query, history)

    if not rewritten_query or len(rewritten_query) > MAX_REWRITTEN_QUERY_CHARS:
        logger.warning(
            "Kết quả viết lại câu hỏi rỗng hoặc quá dài (length=%d)",
            len(rewritten_query),
        )
        _last_rewrite_status.set("error")
        return _fallback_retrieval_query(query, history)
    _last_rewrite_status.set("unchanged" if rewritten_query == query else "rewritten")
    return rewritten_query


async def retrieve_contexts(
    query: str,
    top_k: int = 3,
    similarity_threshold: float | None = None,
    category_filter: str | None = None,
    retrieval_timeout: float = 6.0,
    deadline: float | None = None,
) -> list[dict]:
    """Luồng Query Realtime (Zalo Chat): Embed câu hỏi + Truy vấn HNSW trong giới hạn timeout.
    similarity_threshold: None -> lấy theo resolve_similarity_threshold().
    deadline: thời điểm kết thúc tổng (time.monotonic). Nếu có, thời gian truy xuất không vượt quá phần còn lại."""
    threshold = resolve_similarity_threshold(similarity_threshold)

    async def _run_retrieval() -> list[dict]:
        query_vector = await embed_queries(query)
        return await search_similar_vectors(
            query_vector=query_vector,
            top_k=top_k,
            similarity_threshold=threshold,
            category_filter=category_filter,
        )

    timeout = retrieval_timeout
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise TransientServiceException(
                get_profile().messages.retrieval_deadline_exceeded
            )

    try:
        return await asyncio.wait_for(_run_retrieval(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise TransientServiceException(
            get_profile().messages.retrieval_timeout.format(timeout=timeout)
        ) from exc

# Hàm điều phối chính: ghép context vào prompt và trả về câu trả lời đúng cấu trúc AnswerBase.
async def generate_answer(
    query: str,
    retrieved_contexts: list[str],
    source_index: dict[str, str] | None = None,
    deadline: float | None = None,
    history: list[dict[str, str]] | None = None,
    matches: list[dict] | None = None,
) -> AnswerBase:
    """source_index: map từ khóa chuẩn hóa -> trích dẫn chuẩn (sinh từ metadata). Dùng để kiểm chứng sources của LLM.
    matches: các đoạn đã truy xuất, dùng để giữ nguồn nhà thờ được nhắc trong câu trả lời.
    deadline: thời điểm kết thúc tổng (time.monotonic). Mỗi model chỉ được dùng tối đa phần thời gian còn lại."""

    emergency_response = check_input_guardrail(query)
    if emergency_response:
        return emergency_response

    if deadline is None:
        deadline = time.monotonic() + settings.ANSWER_TOTAL_TIMEOUT

    profile = get_profile()
    context_str = "\n---\n".join(retrieved_contexts)
    # Chỉ ghép Context và câu hỏi; chỉ dẫn vai trò được truyền riêng trong system instruction.
    full_prompt = (
        f"{_format_history(history)}"
        f"{profile.labels.context}\n{context_str}\n\n"
        f"{profile.labels.question} {query}"
    )

    last_error: Exception | None = None
    for index, model in enumerate(LLM_MODELS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning("Hết thời gian chờ tổng, không gọi thêm model nào sau %s", model)
            break

        has_next = index + 1 < len(LLM_MODELS)
        fallback_reserve = min(LLM_TIMEOUT_S, remaining) if has_next else 0.0
        model_budget = remaining - fallback_reserve
        if model_budget <= 0:
            logger.warning(
                "Không đủ thời gian để gọi %s và giữ ngân sách cho model dự phòng",
                model,
            )
            continue

        try:
            result = await asyncio.wait_for(
                _call_gemini_with_retry(model, full_prompt),
                timeout=model_budget,
            )
            # Không tin sources do LLM sinh: chỉ giữ những nguồn khớp với tài liệu đã truy xuất
            verified_sources = _verify_sources(result.sources, source_index or {})
            linked_matches = [
                item
                for item in matches or []
                if (item.get("metadata") or {}).get("source_url")
            ]
            if linked_matches:
                included_sources = set(verified_sources)
                included_sources.update(_cited_by_answer(result.answer, linked_matches))
                ordered_sources: list[str] = []
                for item in matches or []:
                    citation = _build_citation(item.get("metadata") or {})
                    if citation in included_sources and citation not in ordered_sources:
                        ordered_sources.append(citation)
                verified_sources = ordered_sources
            return result.model_copy(
                update={"sources": verified_sources, "notices": []}
            )

        except NonRetryableError:
            raise

        except errors.APIError as e:
            logger.error(
                "Lỗi gọi Gemini API (model=%s, code=%s, status=%s): %s",
                model, e.code, e.status, e.message,
            )
            if e.code not in RETRYABLE_STATUS_CODES and e.code != 429:
                raise NonRetryableError(
                    message="Dịch vụ tư vấn AI tạm thời không khả dụng, vui lòng thử lại sau.",
                ) from e

            last_error = e
            if has_next:
                logger.warning(
                    "Model %s trả lỗi (code=%s), chuyển sang model dự phòng %s",
                    model, e.code, LLM_MODELS[index + 1],
                )

        except (
            httpx.TransportError,
            httpx2.TransportError,
            asyncio.TimeoutError,
            TimeoutError,
            ConnectionError,
        ) as e:
            last_error = e
            logger.warning(
                "Lỗi kết nối Gemini (model=%s, error=%s): %s",
                model,
                type(e).__name__,
                e,
            )
            if has_next:
                logger.warning(
                    "Chuyển từ model %s sang model dự phòng %s",
                    model,
                    LLM_MODELS[index + 1],
                )

        except Exception as ex:
            # Lỗi cấu hình, parse JSON hoặc validate không phải lỗi kết nối tạm thời.
            logger.exception("Lỗi không xác định khi gọi Gemini (model=%s): %s", model, ex)
            raise NonRetryableError(
                message="Lỗi hệ thống khi gọi dịch vụ tư vấn AI.",
            ) from ex

    # Tất cả model đều quá tải, rate limited hoặc timeout.
    logger.error("Tất cả model dự phòng (%s) đều không khả dụng", ", ".join(LLM_MODELS))
    raise TransientServiceException(
        "Dịch vụ tư vấn AI tạm thời quá tải hoặc hết thời gian phản hồi, vui lòng thử lại sau ít phút."
    ) from last_error

def _deepest_title(headers: object) -> str | None:
    if not isinstance(headers, dict):
        return None

    titled_headers = []
    for key, value in headers.items():
        match = re.fullmatch(r"h(\d+)", key)
        if match and isinstance(value, str) and value.strip():
            titled_headers.append((int(match.group(1)), value.strip()))
    if not titled_headers:
        return None
    return max(titled_headers, key=lambda header: header[0])[1]


def _build_citation(meta: dict) -> str:
    """Tạo trích dẫn chuẩn từ metadata: tên nguồn + tiêu đề phân cấp hoặc số trang nếu có"""
    source = meta.get("source", get_profile().messages.default_citation_source)
    headers = meta.get("headers")
    source_url = meta.get("source_url")

    if source_url:
        title = _deepest_title(headers)
        if title:
            return f"{title}: {source_url}"

    # Ghép chuỗi phân cấp tiêu đề (h1 > h2...) nếu có, không thì fallback sang số trang hoặc tên nguồn
    if isinstance(headers, dict) and headers:
        section = " > ".join(str(v) for v in headers.values() if v)
        return f"{source} ({section})" if section else source
    if meta.get("page"):
        return f"{source} (Trang {meta['page']})"
    return source


def _normalize_source_key(value: str) -> str:
    """Chuẩn hóa để so khớp nguồn: Unicode NFC, không phân biệt hoa thường, gộp khoảng trắng"""
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _build_source_index(matches: list[dict]) -> dict[str, str]:
    """Lập bảng tra cứu từ trích dẫn, tiêu đề và URL về trích dẫn chuẩn."""
    index: dict[str, str] = {}
    for item in matches:
        meta = item.get("metadata") or {}
        citation = _build_citation(meta)
        index.setdefault(_normalize_source_key(citation), citation)

        source_url = meta.get("source_url")
        if source_url:
            title = _deepest_title(meta.get("headers"))
            if title:
                index.setdefault(_normalize_source_key(title), citation)
            index.setdefault(_normalize_source_key(str(source_url)), citation)
            continue

        source = meta.get("source")
        if source:
            index.setdefault(_normalize_source_key(str(source)), citation)
    return index


def _cited_by_answer(answer: str, matches: list[dict]) -> list[str]:
    """Trả về trích dẫn nhà thờ có tiêu đề xuất hiện trong câu trả lời, theo thứ tự matches."""
    normalized_answer = _normalize_source_key(answer)
    citations: list[str] = []
    for item in matches:
        meta = item.get("metadata") or {}
        if not meta.get("source_url"):
            continue

        title = _deepest_title(meta.get("headers"))
        if not title:
            continue
        title_variants = {
            _normalize_source_key(title),
            _normalize_source_key(re.sub(r"\s*\([^)]*\)", "", title).strip()),
        }
        if not any(
            re.search(rf"(?<!\w){re.escape(variant)}(?!\w)", normalized_answer)
            for variant in title_variants
            if variant
        ):
            continue

        citation = _build_citation(meta)
        if citation not in citations:
            citations.append(citation)
    return citations


def _verify_sources(llm_sources: list[str], source_index: dict[str, str]) -> list[str]:
    """Chỉ giữ các nguồn LLM trả về khớp với nguồn đã truy xuất; loại trùng, giữ thứ tự. Không khớp thì trả về rỗng."""
    verified: list[str] = []
    for raw in llm_sources:
        canonical = source_index.get(_normalize_source_key(raw))
        if canonical and canonical not in verified:
            verified.append(canonical)
    return verified

def _format_history(history: list[dict[str, str]] | None) -> str:
    """Chỉ dùng để hiểu câu hỏi nối tiếp. Không phải nguồn trích dẫn."""
    if not history:
        return ""
    lines = [
        f"{'Người dùng' if turn['role'] == 'user' else 'Trợ lý'}: {turn['content']}"
        for turn in history
    ]
    return (
        f"{get_profile().labels.history}\n"
        + "\n".join(lines)
        + "\n\n"
    )


# Hàm chuyển danh sách kết quả từ pgvector thành các khối text có ghi rõ nguồn & tiêu đề để LLM trích dẫn chuẩn
def _format_retrieved_contexts(matches: list[dict]) -> list[str]:
    """Định dạng kết quả từ pgvector kèm metadata nguồn rõ ràng để LLM trích dẫn chính xác"""
    formatted_contexts: list[str] = []
    for idx, item in enumerate(matches, start=1):
        meta = item.get("metadata") or {}
        citation = _build_citation(meta)

        formatted_contexts.append(
            f"[Tài liệu {idx} | Nguồn: {citation} | Độ tương đồng: {item['similarity']}]\n"
            f"{item['content']}"
        )
    return formatted_contexts


# Hàm điều phối trọn luồng hỏi - đáp RAG: Guardrail -> Tìm vector -> Chặn nếu rỗng -> Ghép ngữ cảnh & gọi LLM
async def answer_query(
    query: str,
    top_k: int | None = None,
    similarity_threshold: float | None = None,
    category_filter: str | None = None,
    history: list[dict[str, str]] | None = None,
) -> AnswerBase:
    """Pipeline RAG hoàn chỉnh: Guardrail -> Retrieve pgvector -> Format Context -> Generate LLM.
    Toàn bộ pipeline (trừ guardrail) nằm trong deadline tổng settings.ANSWER_TOTAL_TIMEOUT."""
    # Bước 1: Kiểm tra từ khóa cấp cứu ngay từ đầu (0ms DB, 0 token LLM)
    emergency_response = check_input_guardrail(query)
    if emergency_response:
        return emergency_response

    profile = get_profile()
    if top_k is None:
        top_k = retrieval_top_k(profile)

    deadline = time.monotonic() + settings.ANSWER_TOTAL_TIMEOUT

    original_query = query
    has_history = bool(history)
    rewrite_token = _last_rewrite_status.set(None)
    try:
        rewritten_query = await rewrite_query(
            original_query,
            history,
            deadline=deadline,
        )
        rewrite_status = _last_rewrite_status.get()
    finally:
        _last_rewrite_status.reset(rewrite_token)
    if rewrite_status is None:
        if not settings.QUERY_REWRITE_ENABLED:
            rewrite_status = "disabled"
        elif rewritten_query != original_query:
            rewrite_status = "rewritten"
        else:
            rewrite_status = "unchanged"
    logger.info(
        "Query rewrite for retrieval: status=%s has_history=%s history_count=%d original=%r rewritten=%r",
        rewrite_status,
        has_history,
        len(history or []),
        original_query,
        rewritten_query,
    )

    # Bước 2: Nhúng câu hỏi và truy vấn các đoạn tài liệu liên quan nhất từ PostgreSQL
    matches = await retrieve_contexts(
        query=rewritten_query,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
        category_filter=category_filter,
        deadline=deadline,
    )

    # Bước 3: Nếu không có chunk nào đạt ngưỡng tương đồng thì từ chối lịch sự, không gọi LLM đoán mò
    if not matches:
        return get_answer_model()(
            answer=get_profile().messages.no_context,
            sources=[],
            urgency_flag=False,
        )

    # Bước 4: Chuẩn hóa context kèm thông tin nguồn rồi gọi hàm sinh câu trả lời có cấu trúc
    formatted_contexts = _format_retrieved_contexts(matches)
    result = await generate_answer(
        query=original_query,
        retrieved_contexts=formatted_contexts,
        source_index=_build_source_index(matches),
        deadline=deadline,
        history=history,
        matches=matches,
    )
    result.notices = []
    if profile.scope_limits is not None:
        similarities = [match["similarity"] for match in matches]
        spread = max(similarities) - min(similarities)
        margin = profile.scope_limits.truncation_margin
        attached = len(matches) >= top_k and spread <= margin
        logger.info(
            "scope notice: n=%d spread=%.3f margin=%.3f attached=%s",
            len(matches),
            spread,
            margin,
            attached,
        )
        if attached:
            return _attach_retrieval_limit_notice(
                result,
                notice=profile.scope_limits.list_notice,
            )
    return result