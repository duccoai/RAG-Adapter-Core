import argparse
import csv
import difflib
import html
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

SITE_ROOT = "https://giothanhle.net"
API_ENDPOINT = f"{SITE_ROOT}/wp-json/wp/v2/properties"
DEFAULT_PDF = (
    PROJECT_ROOT
    / "data"
    / "raw_pdfs"
    / "liturgy"
    / "tra_cuu_phung_vu_tphcm.pdf"
)
DEFAULT_OUTPUT = DEFAULT_PDF.with_suffix(".sources.csv")
CSV_FIELDS = ["title", "url", "verified_at", "status", "matched_title"]


def _comparison_key(value: str) -> str:
    value = html.unescape(value).casefold()
    value = re.sub(r"^giờ lễ\s+", "", value)
    value = re.sub(r"\s*[-–—]\s*giờ lễ$", "", value)
    value = re.sub(r"\([^)]*\)", " ", value)
    value = unicodedata.normalize("NFD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = re.sub(r"^(?:nhà thờ|giáo xứ|giáo họ)\s+", "", value)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value).split())


def extract_church_sections(pdf_path: Path) -> list[tuple[str, list[str]]]:
    from app.services import ingestion

    markdown = ingestion.clean_markdown_text(ingestion.pdf_to_markdown(pdf_path))
    markdown = ingestion._promote_bold_church_titles(markdown)
    chunks = ingestion.chunk_markdown(markdown, source=pdf_path.name)
    sections: dict[str, set[str]] = {}
    for chunk in chunks:
        title = chunk["metadata"]["headers"].get("h4")
        if not title or "nhà thờ" not in title.casefold():
            continue
        title = ingestion._clean_header_text(title)
        urls = re.findall(r"https?://[^\s|)<>]+", chunk["content"])
        sections.setdefault(title, set()).update(
            url.rstrip(".,;") for url in urls
        )
    return [(title, sorted(urls)) for title, urls in sections.items()]


def fetch_site_listings() -> list[dict[str, str]]:
    listings: list[dict[str, str]] = []
    page = 1
    total_pages = 1

    while page <= total_pages:
        query = urlencode(
            {
                "per_page": 100,
                "page": page,
                "_fields": "title,link",
            }
        )
        request = Request(
            f"{API_ENDPOINT}?{query}",
            headers={"User-Agent": "RAG-Adapter-Core source map builder"},
        )
        with urlopen(request, timeout=30) as response:
            batch = json.load(response)
            total_pages = int(response.headers.get("X-WP-TotalPages", "1"))

        if not isinstance(batch, list):
            raise RuntimeError("The giothanhle.net listing API returned invalid data.")

        for item in batch:
            title = item.get("title", {}).get("rendered")
            url = item.get("link")
            if not isinstance(title, str) or not isinstance(url, str):
                continue
            parsed_url = urlparse(url)
            if (
                parsed_url.scheme != "https"
                or parsed_url.hostname != "giothanhle.net"
                or not parsed_url.path.startswith("/gio-le/")
            ):
                continue
            listings.append({"title": html.unescape(title), "url": url})
        page += 1

    return listings


def _select_candidate(
    title: str,
    listings: list[dict[str, str]],
) -> tuple[str, str, float]:
    title_key = _comparison_key(title)
    candidates = [
        (
            difflib.SequenceMatcher(
                None,
                title_key,
                _comparison_key(listing["title"]),
            ).ratio(),
            listing,
        )
        for listing in listings
    ]
    if not candidates:
        return "", "", 0.0

    score, listing = max(candidates, key=lambda candidate: candidate[0])
    if title_key and score >= 0.55:
        return listing["url"], listing["title"], score
    return "", "", score


def _read_verified_rows(output_path: Path) -> dict[str, dict[str, str]]:
    if not output_path.exists():
        return {}
    with output_path.open(encoding="utf-8-sig", newline="") as source_file:
        return {
            _comparison_key(row["title"]): row
            for row in csv.DictReader(source_file)
            if row.get("title")
            and row.get("url")
            and row.get("verified_at", "").strip()
        }


def build_source_map(
    pdf_path: Path,
    output_path: Path,
    listings: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    verified_rows = _read_verified_rows(output_path)
    listings = fetch_site_listings() if listings is None else listings
    listing_titles_by_url = {
        listing["url"]: listing["title"]
        for listing in listings
    }
    rows = []

    for title, section_urls in extract_church_sections(pdf_path):
        verified = verified_rows.get(_comparison_key(title))
        if verified:
            rows.append(
                {
                    "title": title,
                    "url": verified["url"],
                    "verified_at": verified["verified_at"],
                    "status": "verified",
                    "matched_title": verified.get("matched_title", ""),
                }
            )
            continue

        embedded_urls = [
            url
            for url in section_urls
            if urlparse(str(url)).hostname == "giothanhle.net"
            and urlparse(str(url)).path.startswith("/gio-le/")
        ]
        if len(embedded_urls) == 1:
            url = embedded_urls[0]
            matched_title = listing_titles_by_url.get(url, "")
            status = "review"
        elif len(embedded_urls) > 1:
            url = ""
            matched_title = "Multiple source URLs embedded in PDF"
            status = "review"
        else:
            url, matched_title, score = _select_candidate(title, listings)
            status = "review" if url and score >= 0.55 else "missing"

        rows.append(
            {
                "title": title,
                "url": url,
                "verified_at": "",
                "status": status,
                "matched_title": matched_title,
            }
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as source_file:
        writer = csv.DictWriter(source_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    return rows


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    os.environ["DOMAIN_PROFILE"] = "liturgy"
    os.environ.setdefault(
        "DOMAIN_PROFILE_DIR",
        str(PROJECT_ROOT / "config" / "domains"),
    )
    parser = argparse.ArgumentParser(
        description="Build a reviewable church-to-URL source map from a liturgy PDF."
    )
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    rows = build_source_map(args.pdf, args.output)
    counts = {
        status: sum(row["status"] == status for row in rows)
        for status in ("verified", "review", "missing")
    }
    print(f"Wrote {len(rows)} church rows to {args.output}")
    print(
        "Status counts: "
        + ", ".join(f"{status}={count}" for status, count in counts.items())
    )
    for row in rows:
        if row["status"] != "verified":
            print(
                f'{row["status"]}: {row["title"]} -> '
                f'{row["matched_title"] or "(no candidate)"} {row["url"]}'
            )


if __name__ == "__main__":
    main()
