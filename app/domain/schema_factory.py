from functools import lru_cache
from typing import Any

from pydantic import Field, create_model

from app.domain.profile import DomainProfile, get_profile
from app.schemas.answer import AnswerBase
from app.schemas.chat_schema import ChatResponseBase

_TYPE_NAMES: dict[str, type] = {
    "str": str,
    "string": str,
    "int": int,
    "integer": int,
    "float": float,
    "number": float,
    "bool": bool,
    "boolean": bool,
}
_NONE_NAMES = {"none", "null"}


def _resolve_field_type(type_spec: Any) -> Any:
    if not isinstance(type_spec, str) or not type_spec.strip():
        raise ValueError("answer_schema field type must be a non-empty string.")

    type_name = type_spec.strip().lower()
    union_parts = [part.strip() for part in type_name.split("|")]
    if len(union_parts) > 1:
        none_parts = [part for part in union_parts if part in _NONE_NAMES]
        if len(union_parts) != 2 or len(none_parts) != 1:
            raise ValueError(f"Unsupported answer_schema field type: {type_spec}")
        value_type = next(part for part in union_parts if part not in _NONE_NAMES)
        return _resolve_field_type(value_type) | None

    if type_name.startswith("list[") and type_name.endswith("]"):
        item_type = type_name[5:-1].strip()
        return list[_resolve_field_type(item_type)]

    try:
        return _TYPE_NAMES[type_name]
    except KeyError as exc:
        raise ValueError(f"Unsupported answer_schema field type: {type_spec}") from exc


def build_answer_model(profile: DomainProfile) -> type[AnswerBase]:
    """Build the profile-specific Pydantic response model."""
    model_fields: dict[str, tuple[Any, Any]] = {
        "notices": (
            list[str],
            Field(
                default_factory=lambda: [profile.messages.disclaimer],
                exclude="disclaimer" in profile.answer_schema,
                description="Notices to include with the answer.",
            ),
        )
    }

    for field_name, field_config in profile.answer_schema.items():
        if not isinstance(field_config, dict):
            raise ValueError(
                f"answer_schema field '{field_name}' must be a mapping."
            )

        field_type = _resolve_field_type(field_config.get("type"))
        default = field_config.get("default", ...)
        if field_name == "disclaimer" and "default" not in field_config:
            default = profile.messages.disclaimer
        field_options = {}
        if "description" in field_config:
            field_options["description"] = field_config["description"]
        model_fields[field_name] = (
            field_type,
            Field(default=default, **field_options),
        )

    model_name = f"{profile.name.title()}Answer"
    return create_model(
        model_name,
        __base__=AnswerBase,
        **model_fields,
    )


def _build_response_extra_fields(
    profile: DomainProfile,
) -> dict[str, tuple[Any, Any]]:
    """Build Pydantic field definitions for profile-specific HTTP response fields."""
    model_fields: dict[str, tuple[Any, Any]] = {}
    for field_name, field_config in profile.answer_schema.items():
        if field_name == "disclaimer":
            continue
        if not isinstance(field_config, dict):
            raise ValueError(
                f"answer_schema field '{field_name}' must be a mapping."
            )

        field_type = _resolve_field_type(field_config.get("type"))
        default = field_config.get("default", ...)
        field_options = {}
        if "description" in field_config:
            field_options["description"] = field_config["description"]
        model_fields[field_name] = (
            field_type,
            Field(default=default, **field_options),
        )
    return model_fields


def response_extra_fields() -> tuple[str, ...]:
    """Return the active profile's HTTP response fields, excluding disclaimer."""
    return tuple(
        field_name
        for field_name in get_profile().answer_schema
        if field_name != "disclaimer"
    )


def build_response_model(profile: DomainProfile) -> type[ChatResponseBase]:
    """Build the profile-specific HTTP response model."""
    return create_model(
        f"{profile.name.title()}ChatResponse",
        __base__=ChatResponseBase,
        **_build_response_extra_fields(profile),
    )


@lru_cache(maxsize=1)
def get_response_model() -> type[ChatResponseBase]:
    """Return the cached HTTP response model for the active domain profile."""
    return build_response_model(get_profile())


@lru_cache(maxsize=1)
def get_answer_model() -> type[AnswerBase]:
    """Return the cached answer model for the active domain profile."""
    return build_answer_model(get_profile())


def get_disclaimer(result: Any) -> str:
    """Return an explicit disclaimer, or use notices/profile fallback if absent."""
    if hasattr(result, "disclaimer"):
        disclaimer = getattr(result, "disclaimer")
        return disclaimer.strip() if isinstance(disclaimer, str) else ""

    notices = getattr(result, "notices", [])
    if isinstance(notices, (list, tuple)):
        rendered_notices = "\n".join(
            notice.strip()
            for notice in notices
            if isinstance(notice, str) and notice.strip()
        )
        if rendered_notices:
            return rendered_notices

    return get_profile().messages.disclaimer.strip()
