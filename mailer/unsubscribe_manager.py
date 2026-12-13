from __future__ import annotations
from database import connect, now_iso

def unsubscribe(email: str, reason: str = "user opt-out", source: str = "local"):
    normalized = (email or "").strip().casefold()
    if not normalized or "@" not in normalized:
        raise ValueError("A valid email address is required for opt-out.")
    domain = normalized.rsplit("@", 1)[1]
    with connect() as db:
        db.execute("INSERT OR IGNORE INTO blacklist(email,normalized_email,domain,reason,source,created_at) VALUES(?,?,?,?,?,?)",
                   (email.strip(), normalized, domain, reason, source, now_iso()))
        db.execute("UPDATE contacts SET status='UNSUBSCRIBED' WHERE normalized_email=?", (normalized,))
        db.execute("INSERT INTO email_events(recipient,event_type,detail,created_at) VALUES(?,?,?,?)",
                   (email.strip(), "UNSUBSCRIBED", reason, now_iso()))

def is_suppressed(email: str) -> bool:
    normalized = (email or "").strip().casefold()
    domain = normalized.rsplit("@", 1)[-1] if "@" in normalized else ""
    with connect() as db:
        return db.execute("SELECT 1 FROM blacklist WHERE normalized_email=? OR domain=? LIMIT 1",
                          (normalized, domain)).fetchone() is not None
