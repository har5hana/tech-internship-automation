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
        clean = re.sub(r"\s*[|–—-]\s*(?:Indeed|Glassdoor|LinkedIn|Naukri|Greenhouse|Lever|Workday)\s*$",
                       "", title, flags=re.I).strip()
        if re.search(r"\bat\s+", clean, re.I):
            name = re.split(r"\bat\s+", clean, flags=re.I)[-1].strip()
        else:
            parts = re.split(r"\s+[|–—-]\s+", clean)
            if len(parts) > 1:
                name = parts[-1].strip()
    if len(name) > 100 or re.search(r"\b(?:jobs?|careers?|internships?|job search)\b", name, re.I):
        name = ""
    return {"name": name, "domain": domain,
            "website": f"https://{domain}" if domain else "", "evidence": snippet[:300]}
