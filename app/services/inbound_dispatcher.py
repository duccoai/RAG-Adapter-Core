from collections.abc import Awaitable, Callable

from app.channels.base import ChannelAdapter, InboundMessage
from app.channels.formatting import result_to_text, split_text
from app.channels.messages import HINT_TEXT
from app.channels.registry import get_adapter
from app.schemas.medical import MedicalResponseSchema
from app.services.chat_memory_service import answer_with_memory
from app.services.inbound_queue import enqueue_if_new
from app.services.rag_engine import check_input_guardrail

TEXT_MIN_CHARS = 2
TEXT_MAX_CHARS = 1000


async def claim_inbound(message: InboundMessage, adapter: ChannelAdapter) -> bool:
    """Atomically deduplicate and enqueue a new inbound message."""
    return await enqueue_if_new(message, adapter)


def memory_user_id(message: InboundMessage) -> str:
    """Keep Zalo's historical user_id; namespace other channels to avoid collisions."""
    if message.channel == "zalo":
        return message.sender_id
    return f"{message.channel}:{message.sender_id}"


async def prepare_inbound(
    message: InboundMessage,
    *,
    persist_history: bool = True,
) -> tuple[MedicalResponseSchema | None, list[str]]:
    adapter = get_adapter(message.channel)
    text = (message.text or "").strip()
    if not (TEXT_MIN_CHARS <= len(text) <= TEXT_MAX_CHARS):
        return None, [HINT_TEXT]

    emergency = check_input_guardrail(text)
    if emergency is not None:
        chunks = split_text(result_to_text(emergency), limit=adapter.max_message_chars)
        return None, chunks

    result = await answer_with_memory(
        user_id=memory_user_id(message),
        message=text,
        persist_history=persist_history,
    )
    chunks = split_text(result_to_text(result), limit=adapter.max_message_chars)
    return result, chunks


async def _send_inbound_chunks(
    message: InboundMessage,
    chunks: list[str],
    *,
    sent_chunks: int = 0,
    on_chunk_sent: Callable[[int], Awaitable[None]] | None = None,
    deadline: float | None = None,
) -> None:
    adapter = get_adapter(message.channel)
    for index in range(sent_chunks, len(chunks)):
        chunk = chunks[index]
        await _safe_send(adapter, message.sender_id, chunk, deadline=deadline)
        if on_chunk_sent is not None:
            await on_chunk_sent(index + 1)


async def handle_inbound(
    message: InboundMessage,
    *,
    chunks: list[str] | None = None,
    sent_chunks: int = 0,
    persist_history: bool = True,
    on_chunk_sent: Callable[[int], Awaitable[None]] | None = None,
    deadline: float | None = None,
) -> None:
    if chunks is None:
        _, chunks = await prepare_inbound(message, persist_history=persist_history)
    await _send_inbound_chunks(
        message,
        chunks,
        sent_chunks=sent_chunks,
        on_chunk_sent=on_chunk_sent,
        deadline=deadline,
    )


async def _safe_send(
    adapter: ChannelAdapter,
    recipient_id: str,
    text: str,
    *,
    deadline: float | None = None,
) -> None:
    if deadline is None:
        await adapter.send_text(recipient_id, text)
    else:
        await adapter.send_text(recipient_id, text, deadline=deadline)