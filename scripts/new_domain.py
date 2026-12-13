import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path
from typing import Callable

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DOMAIN_NAME_PATTERN = re.compile(r"[a-z0-9_-]+\Z")
SQL_IDENTIFIER_MAX_LENGTH = 63
MAX_VECTOR_TABLE_LENGTH = SQL_IDENTIFIER_MAX_LENGTH - len("idx_") - len(
    "_embedding_hnsw"
)


def _read_template(profile_path: Path) -> dict:
    with profile_path.open(encoding="utf-8") as profile_file:
        profile = yaml.safe_load(profile_file)
    if not isinstance(profile, dict):
        raise RuntimeError(f"Mẫu profile không phải YAML mapping: {profile_path}")
    return profile


def _ask_with_default(
    prompt: str,
    default: str,
    input_fn: Callable[[str], str],
) -> str:
    answer = input_fn(f"{prompt} [{default}]: ").strip()
    return answer or default


def _ask_required(prompt: str, input_fn: Callable[[str], str]) -> str:
    while True:
        answer = input_fn(f"{prompt}: ").strip()
        if answer:
            return answer
        print("Giá trị này không được để trống.")


def _ask_scope_limits(default_enabled: bool, input_fn: Callable[[str], str]) -> bool:
    default_answer = "có" if default_enabled else "không"
    while True:
        answer = input_fn(
            f"Bật giới hạn phạm vi? Nhập có/không [{default_answer}]: "
        ).strip().casefold()
        if not answer:
            return default_enabled
        if answer in {"có", "co", "c", "yes", "y"}:
            return True
        if answer in {"không", "khong", "k", "no", "n"}:
            return False
        print("Vui lòng nhập có hoặc không.")


def _vector_table_name(name: str, template: dict) -> str:
    template_name = template["name"]
    template_table = template["vector_table"]
    if not template_table.startswith(template_name):
        raise RuntimeError(
            "vector_table trong mẫu default phải bắt đầu bằng tên profile."
        )

    suffix = template_table[len(template_name) :]
    stem = name.replace("-", "_")
    if stem[0].isdigit():
        stem = f"domain_{stem}"

    max_stem_length = MAX_VECTOR_TABLE_LENGTH - len(suffix)
    if max_stem_length < 10:
        raise RuntimeError("Hậu tố vector_table trong mẫu default quá dài.")
    if len(stem) > max_stem_length:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
        stem = f"{stem[: max_stem_length - len(digest) - 1]}_{digest}"
    return f"{stem}{suffix}"


def create_domain(
    name: str,
    input_fn: Callable[[str], str] | None = None,
) -> Path:
    if input_fn is None:
        input_fn = input

    if DOMAIN_NAME_PATTERN.fullmatch(name) is None:
        raise ValueError("Tên miền chỉ được gồm chữ thường, số, dấu gạch ngang và gạch dưới.")

    domains_dir = PROJECT_ROOT / "config" / "domains"
    template_dir = domains_dir / "default"
    profile_path = template_dir / "profile.yaml"
    target_dir = domains_dir / name
    raw_pdf_dir = PROJECT_ROOT / "data" / "raw_pdfs" / name

    if target_dir.exists() or target_dir.is_symlink():
        raise FileExistsError(f"Miền đã tồn tại: {name}")

    profile = _read_template(profile_path)
    template_prompt_path = (template_dir / profile["prompt_file"]).resolve()
    display_name = _ask_with_default(
        "Tên hiển thị",
        profile["display_name"],
        input_fn,
    )
    no_context = _ask_with_default(
        "Câu trả lời khi không tìm thấy thông tin",
        profile["messages"]["no_context"],
        input_fn,
    )
    disclaimer = _ask_with_default(
        "Câu miễn trừ",
        profile["messages"]["disclaimer"],
        input_fn,
    )

    default_keywords = profile["emergency"].get("keywords", [])
    keywords_text = _ask_with_default(
        "Từ khóa cấp cứu, phân cách bằng dấu phẩy",
        ", ".join(default_keywords),
        input_fn,
    )
    keywords = [keyword.strip() for keyword in keywords_text.split(",") if keyword.strip()]
    if keywords:
        profile["emergency"]["message"] = _ask_required(
            "Câu trả lời khi phát hiện từ khóa cấp cứu",
            input_fn,
        )
        profile["emergency"]["source"] = _ask_required(
            "Nguồn cho câu trả lời cấp cứu",
            input_fn,
        )
    else:
        profile["emergency"].pop("message", None)
        profile["emergency"].pop("source", None)
    profile["emergency"]["keywords"] = keywords

    scope_limits = profile.get("scope_limits")
    default_scope_enabled = scope_limits is not None
    scope_enabled = _ask_scope_limits(default_scope_enabled, input_fn)
    if not scope_enabled:
        profile["scope_limits"] = None
    elif scope_limits is None:
        profile["scope_limits"] = {}

    vector_table = _vector_table_name(name, profile)
    profile["name"] = name
    profile["display_name"] = display_name
    profile["vector_table"] = vector_table
    profile["prompt_file"] = (Path("prompts") / template_prompt_path.name).as_posix()
    profile["messages"]["no_context"] = no_context
    profile["messages"]["disclaimer"] = disclaimer
    profile.setdefault("ingest", {})["source_dir"] = f"data/raw_pdfs/{name}"

    shutil.copytree(template_dir, target_dir)
    target_prompt_dir = target_dir / "prompts"
    target_prompt_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_prompt_path, target_prompt_dir / template_prompt_path.name)
    with (target_dir / "profile.yaml").open("w", encoding="utf-8") as profile_file:
        yaml.safe_dump(profile, profile_file, allow_unicode=True, sort_keys=False)
    raw_pdf_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tạo profile cho một miền mới.")
    parser.add_argument("name", help="Tên miền gồm chữ thường, số, - hoặc _")
    args = parser.parse_args(argv)

    try:
        create_domain(args.name)
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))

    print(f"Đã tạo miền {args.name}. Các bước tiếp theo:")
    print(f"1. Bỏ PDF vào data/raw_pdfs/{args.name}/.")
    print(f"2. Đặt DOMAIN_PROFILE={args.name} trong file .env.")
    print("3. Nạp tài liệu bằng: python scripts/ingest_pdfs.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
