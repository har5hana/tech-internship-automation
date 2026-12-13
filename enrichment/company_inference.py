from __future__ import annotations
import re
from urllib.parse import urlparse

MULTI_PART_SUFFIXES = {"co.in", "com.au", "co.uk", "com.sg", "co.jp", "com.br"}

def public_suffix_domain(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".").removeprefix("www.")
    pieces = host.split(".")
    if len(pieces) < 2:
        return host
    suffix2 = ".".join(pieces[-2:])
    return ".".join(pieces[-3:]) if suffix2 in MULTI_PART_SUFFIXES and len(pieces) >= 3 else suffix2

def infer_company(url: str, title: str = "", snippet: str = "") -> dict[str, str]:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    domain = public_suffix_domain(host)
    name = ""
    if title:
        parts = re.split(r"\s+(?:\||-|at)\s+", title, flags=re.I)
        name = parts[-1].strip()
    if not name or len(name) > 100:
        name = domain.split(".")[0].replace("-", " ").title() if domain else ""
    return {"name": re.sub(r"\bcareers?\b", "", name, flags=re.I).strip(), "domain": domain,
            "website": f"https://{domain}" if domain else "", "evidence": snippet[:300]}
