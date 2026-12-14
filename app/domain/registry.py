from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import lru_cache
import logging
from pathlib import Path
import re

import yaml
from pydantic import ValidationError

from app.core.config import settings
from app.domain.profile import DomainProfile, _load_profile

logger = logging.getLogger(__name__)
_DOMAIN_NAME_PATTERN = re.compile(r"[a-z0-9_-]+\Z")
_current_domain: ContextVar[str | None] = ContextVar(
    "current_domain",
    default=None,
)


@lru_cache(maxsize=32)
def _cached_profile(profile_root: str, name: str) -> DomainProfile:
    profile = _load_profile(name, Path(profile_root))
    if profile.name != name:
        raise RuntimeError(
            f"Domain profile name '{profile.name}' does not match directory '{name}'."
        )
    return profile


def clear_profile_cache() -> None:
    """Clear cached profile data, primarily for configuration reloads and tests."""
    _cached_profile.cache_clear()


def _validate_name(name: str) -> None:
    if _DOMAIN_NAME_PATTERN.fullmatch(name) is None:
        raise ValueError(f"Invalid domain name: {name!r}")


def _profile_root() -> Path:
    profile_root = Path(settings.DOMAIN_PROFILE_DIR)
    if not profile_root.is_dir():
        raise RuntimeError(
            f"Domain profile directory does not exist: {profile_root}"
        )
    return profile_root


def get_profile(name: str | None = None) -> DomainProfile:
    """Return a named profile or the current/default domain profile."""
    selected_name = name
    if selected_name is None:
        selected_name = _current_domain.get() or settings.DOMAIN_PROFILE
    _validate_name(selected_name)
    return _cached_profile(str(_profile_root().resolve()), selected_name)


def list_domains() -> list[str]:
    """Return the sorted names of valid profiles under the configured profile root."""
    profile_root = _profile_root()
    domains: list[str] = []
    for profile_dir in sorted(profile_root.iterdir()):
        if not profile_dir.is_dir() or not (profile_dir / "profile.yaml").is_file():
            continue
        try:
            get_profile(profile_dir.name)
        except (
            OSError,
            RuntimeError,
            ValidationError,
            ValueError,
            yaml.YAMLError,
        ) as exc:
            logger.warning(
                "Skipping invalid domain profile '%s': %s",
                profile_dir.name,
                exc,
            )
            continue
        domains.append(profile_dir.name)
    return domains


@contextmanager
def domain_context(name: str) -> Generator[DomainProfile, None, None]:
    """Set the current domain for this context and always restore its prior value."""
    profile = get_profile(name)
    token: Token[str | None] = _current_domain.set(name)
    try:
        yield profile
    finally:
        _current_domain.reset(token)
