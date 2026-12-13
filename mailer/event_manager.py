from __future__ import annotations
from database import connect, now_iso

def record_bounce(draft_id: int, detail: str = "Delivery bounced") -> None:
    with connect() as db:
        draft = db.execute("SELECT recipient FROM email_drafts WHERE id=?", (draft_id,)).fetchone()
        if not draft:
            raise ValueError(f"Draft {draft_id} was not found.")
        recipient = draft["recipient"]
        normalized = recipient.strip().casefold()
        domain = normalized.rsplit("@", 1)[-1] if "@" in normalized else ""
        stamp = now_iso()
        db.execute("INSERT INTO email_events(draft_id,recipient,event_type,detail,created_at) VALUES(?,?,?,?,?)",
                   (draft_id, recipient, "BOUNCED", detail[:500], stamp))
        db.execute("UPDATE email_drafts SET status='FAILED',updated_at=? WHERE id=?", (stamp, draft_id))
        db.execute("UPDATE contacts SET status='BOUNCED' WHERE normalized_email=?", (normalized,))
        db.execute("INSERT OR IGNORE INTO blacklist(email,normalized_email,domain,reason,source,created_at) "
                   "VALUES(?,?,?,?,?,?)", (recipient, normalized, domain, "Mail delivery bounced",
                                           f"email draft {draft_id}", stamp))
