from __future__ import annotations
from urllib.parse import urlparse
from .company_inference import public_suffix_domain

def domain_from_url(url: str) -> str:
    return public_suffix_domain((urlparse(url).hostname or "").lower().removeprefix("www."))

def domain_from_email(address: str) -> str:
    if "@" not in (address or ""):
        return ""
    return public_suffix_domain(address.rsplit("@", 1)[1].lower())
