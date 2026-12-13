from __future__ import annotations
import re
from urllib.parse import urlsplit, urlunsplit
from rapidfuzz import fuzz
from database import canonicalize_url

def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (value or "").lower())).strip()

def normalize_title_company_location(title: str, company: str, location: str) -> str:
    return "|".join(normalize_text(x) for x in (title, company, location))

def deduplicate(items: list[dict], threshold: int = 94) -> list[dict]:
    """Remove exact URLs and near-identical title/company/location records."""
    seen_urls: set[str] = set()
    fingerprints: list[str] = []
    result: list[dict] = []
    for item in items:
        url = canonicalize_url(item.get("url", ""))
        if url and url in seen_urls:
            continue
        fp = normalize_title_company_location(item.get("title", ""), item.get("company", ""), item.get("location", ""))
        if fp.strip("|") and any(fuzz.ratio(fp, other) >= threshold for other in fingerprints):
            continue
        if url:
            seen_urls.add(url)
        fingerprints.append(fp)
        result.append(item)
    return result
