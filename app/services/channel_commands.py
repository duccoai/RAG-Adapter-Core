from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from app.core.config import settings
from app.domain.registry import get_profile, list_domains
from app.services.chat_domain import resolve_chat_domain, set_chat_domain

_COMMAND_NAMES = frozenset({"domains", "domain"})


@dataclass(frozen=True)
class ChannelCommand:
    name: str
    argument: str


class DomainsListTexts(BaseModel):
    title: str = Field(min_length=1)
    item: str = Field(min_length=1)
    empty: str = Field(min_length=1)
    current: str = Field(min_length=1)


class ChannelCommandTexts(BaseModel):
    domains: DomainsListTexts
    domain_usage: str = Field(min_length=1)
    domain_switched: str = Field(min_length=1)
    domain_unknown: str = Field(min_length=1)


def parse_command(text: str) -> ChannelCommand | None:
    """Nhận diện /domains và /domain <tên>; bỏ hậu tố @tên_bot của Telegram."""
    if not text.startswith("/"):
        return None
    parts = text.split(maxsplit=1)
    name = parts[0][1:].split("@", 1)[0].casefold()
    if name not in _COMMAND_NAMES:
        return None
    argument = parts[1].strip() if len(parts) > 1 else ""
    return ChannelCommand(name=name, argument=argument)


def _texts_path() -> Path:
    return Path(settings.DOMAIN_PROFILE_DIR).resolve().parent / "defaults" / "channel_commands.yaml"


@lru_cache(maxsize=8)
def _load_texts(path: str) -> ChannelCommandTexts:
    with Path(path).open(encoding="utf-8") as texts_file:
        data = yaml.safe_load(texts_file)
    return ChannelCommandTexts.model_validate(data)


def load_command_texts() -> ChannelCommandTexts:
    return _load_texts(str(_texts_path()))


async def _render_domains(
    texts: ChannelCommandTexts,
    channel: str,
    chat_id: str,
    redis: Redis,
) -> str:
    domains = list_domains()
    if not domains:
        return texts.domains.empty
    lines = [texts.domains.title]
    lines.extend(
        texts.domains.item.format(name=name, display_name=get_profile(name).display_name)
        for name in domains
    )
    current = await resolve_chat_domain(redis, channel, chat_id)
    lines.append("")
    lines.append(
        texts.domains.current.format(
            name=current,
            display_name=get_profile(current).display_name,
        )
    )
    return "\n".join(lines)


async def run_channel_command(
    command: ChannelCommand,
    channel: str,
    chat_id: str,
    redis: Redis,
) -> str:
    """Thực thi lệnh và trả nội dung phản hồi; lệnh đổi miền chỉ lưu khi miền hợp lệ."""
    texts = load_command_texts()
    if command.name == "domains":
        return await _render_domains(texts, channel, chat_id, redis)

    requested = command.argument
    if not requested:
        return texts.domain_usage
    if requested not in list_domains():
        return texts.domain_unknown.format(name=requested)

    await set_chat_domain(redis, channel, chat_id, requested)
    return texts.domain_switched.format(
        name=requested,
        display_name=get_profile(requested).display_name,
    )
