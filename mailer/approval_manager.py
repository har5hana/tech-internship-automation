from __future__ import annotations
from database import connect, now_iso

def pending_drafts():
    with connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT d.*,j.title AS job_title,j.company AS company_name FROM email_drafts d "
            "LEFT JOIN jobs j ON j.id=d.job_id WHERE d.status='AWAITING_APPROVAL' ORDER BY d.created_at")]

def approve_draft(draft_id: int) -> None:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM email_drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            raise ValueError(f"Draft {draft_id} was not found.")
        if row["status"] != "AWAITING_APPROVAL":
            raise ValueError(f"Draft {draft_id} cannot be approved from status {row['status']}.")
        from mailer.draft_integrity import content_fingerprint
        fingerprint = content_fingerprint(dict(row))
        cursor = db.execute("""UPDATE email_drafts SET status='APPROVED',approved_at=?,
            approved_fingerprint=?,updated_at=? WHERE id=? AND status='AWAITING_APPROVAL'""",
                   (now_iso(), fingerprint, now_iso(), draft_id))
        if cursor.rowcount != 1:
            raise ValueError(f"Draft {draft_id} changed before approval was recorded.")

def save_draft_edits(draft_id: int, subject: str, body: str) -> None:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status FROM email_drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            raise ValueError(f"Draft {draft_id} was not found.")
        if row["status"] not in ("AWAITING_APPROVAL", "APPROVED"):
            raise ValueError(f"Draft {draft_id} cannot be edited from status {row['status']}.")
        # Any edit after approval invalidates that approval; review the final text again.
        db.execute("""UPDATE email_drafts SET subject=?,body=?,status='AWAITING_APPROVAL',
            approved_at=NULL,approved_fingerprint=NULL,updated_at=?
            WHERE id=? AND status IN ('AWAITING_APPROVAL','APPROVED')""",
            (subject, body, now_iso(), draft_id))

def reject_draft(draft_id: int, reason: str = "") -> None:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status FROM email_drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            raise ValueError(f"Draft {draft_id} was not found.")
        if row["status"] not in ("AWAITING_APPROVAL", "APPROVED"):
            raise ValueError(f"Draft {draft_id} cannot be rejected from status {row['status']}.")
        cursor = db.execute("""UPDATE email_drafts SET status='REJECTED',rejection_reason=?,updated_at=?
            WHERE id=? AND status IN ('AWAITING_APPROVAL','APPROVED')""",
                   (reason, now_iso(), draft_id))
        if cursor.rowcount != 1:
            raise ValueError(f"Draft {draft_id} changed before rejection was recorded.")

def mark_contact_verified(contact_id: int, source_url: str) -> None:
    if not source_url.startswith(("https://", "http://")):
        raise ValueError("Provide the public page URL where you manually confirmed this address.")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not row:
            raise ValueError(f"Contact {contact_id} was not found.")
        db.execute("UPDATE contacts SET verification_status='VERIFIED',source_url=? WHERE id=?",
                   (source_url, contact_id))
