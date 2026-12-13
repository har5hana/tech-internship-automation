from __future__ import annotations
import re
from email_validator import validate_email as _validate_email, EmailNotValidError

def normalize_email(address: str) -> str:
    return (address or "").strip().casefold()

def validate_email(address: str, check_deliverability: bool = False) -> bool:
    """Validate address syntax only; never probe SMTP or claim inbox deliverability."""
    if not address or len(address) > 254:
        return False
    try:
        _validate_email(address.strip(), check_deliverability=check_deliverability)
        return True
    except EmailNotValidError:
        return False

def extract_public_emails(text: str) -> list[str]:
    candidates = re.findall(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", text or "", re.I)
    return list(dict.fromkeys(x for x in candidates if validate_email(x)))
