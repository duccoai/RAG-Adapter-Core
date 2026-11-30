from app.channels.base import ChannelAdapter, InboundMessage
from app.channels.formatting import result_to_text, split_text
from app.channels.messages import HINT_TEXT
from app.channels.registry import get_adapter
from app.services.chat_memory_service import answer_with_memory
from app.services.inbound_queue import enqueue_if_new

TEXT_MIN_CHARS = 2
TEXT_MAX_CHARS = 1000


async def claim_inbound(message: InboundMessage, adapter: ChannelAdapter) -> bool:
    """Atomically deduplicate and enqueue a new inbound message."""
    return await enqueue_if_new(message, adapter)


def _memory_user_id(message: InboundMessage) -> str:
    """Keep Zalo's historical user_id; namespace other channels to avoid collisions."""
    if message.channel == "zalo":
        return message.sender_id
    return f"{message.channel}:{message.sender_id}"


async def handle_inbound(message: InboundMessage) -> None:
    adapter = get_adapter(message.channel)
    text = (message.text or "").strip()
    if not (TEXT_MIN_CHARS <= len(text) <= TEXT_MAX_CHARS):
        await _safe_send(adapter, message.sender_id, HINT_TEXT)
        return

    memory_user_id = _memory_user_id(message)
    result = await answer_with_memory(user_id=memory_user_id, message=text)
    chunks = split_text(result_to_text(result), limit=adapter.max_message_chars)

    for chunk in chunks:
        await _safe_send(adapter, message.sender_id, chunk)


async def _safe_send(adapter: ChannelAdapter, recipient_id: str, text: str) -> None:
    await adapter.send_text(recipient_id, text)