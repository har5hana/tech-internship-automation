from __future__ import annotations
import smtplib
from email.message import EmailMessage
from pathlib import Path
from config import SMTP_HOST, SMTP_PORT, secret
from database import connect, now_iso
from .safety_checks import check_send_allowed, reserve_send

class MailSendError(RuntimeError):
    pass

def verify_connection() -> None:
    """Authenticate with Gmail SMTP without sending a message."""
    sender = secret("GMAIL_ADDRESS")
    password = secret("GMAIL_APP_PASSWORD")
    if not sender or not password or "replace_with" in password:
        raise MailSendError("GMAIL_ADDRESS and a real GMAIL_APP_PASSWORD are required in local .env.")
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=25) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(sender, password)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailSendError(f"Gmail SMTP verification failed: {type(exc).__name__}") from exc

def _message(draft: dict, sender: str, attachment_data: bytes | None = None,
             attachment_name: str = "") -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = draft["recipient"]
    message["Subject"] = draft["subject"]
    message.set_content(draft["body"])
    if attachment_data is not None:
        message.add_attachment(attachment_data, maintype="application", subtype="pdf",
                              filename=attachment_name)
    return message

def send_approved(draft_id: int) -> dict:
    """Send an individually approved draft after an atomic, one-at-a-time safety reservation."""
    preflight = check_send_allowed(draft_id)
    sender = secret("GMAIL_ADDRESS")
    password = secret("GMAIL_APP_PASSWORD")
    if not sender or not password or "replace_with" in password:
        raise MailSendError("GMAIL_ADDRESS and a real GMAIL_APP_PASSWORD are required in local .env.")
    attachment_data, attachment_name = None, ""
    attachment = preflight.get("resume_path")
    if attachment:
        path = Path(attachment)
        if not path.is_file() or path.suffix.lower() != ".pdf":
            raise MailSendError("Selected resume attachment is missing or is not a PDF.")
        attachment_data = path.read_bytes()
        attachment_name = path.name
    message = _message(preflight, sender, attachment_data, attachment_name)

    # The reservation rechecks approval, contact status, opt-out, cap, delay and
    # the payload fingerprint while holding SQLite's write lock. A second process
    # cannot send the same draft or exceed the one-at-a-time global send rule.
    draft = reserve_send(draft_id)
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=25) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(sender, password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        code = getattr(exc, "smtp_code", None)
        refused = getattr(exc, "recipients", {}) or {}
        refused_codes = [item[0] for item in refused.values() if isinstance(item, tuple) and item]
        permanent_codes = [int(value) for value in refused_codes if int(value) >= 500]
        permanent = (code is not None and int(code) >= 500) or bool(permanent_codes)
        invalid_recipient = isinstance(exc, smtplib.SMTPRecipientsRefused) and bool(permanent_codes)
        detail = "permanent SMTP failure" if permanent else "temporary SMTP failure"
        stamp = now_iso()
        with connect() as db:
            db.execute("INSERT INTO email_events(draft_id,recipient,event_type,detail,created_at) VALUES(?,?,?,?,?)",
                       (draft_id, draft["recipient"], "FAILED", detail, stamp))
            db.execute("""UPDATE email_drafts SET status=?,approved_at=NULL,approved_fingerprint=NULL,
                updated_at=?,rejection_reason=? WHERE id=? AND status='SENDING'""",
                ("FAILED" if permanent else "AWAITING_APPROVAL", stamp,
                 "SMTP failed; review and approve again before any retry.", draft_id))
            if invalid_recipient:
                normalized = draft["recipient"].strip().casefold()
                db.execute("UPDATE contacts SET status='INVALID',verification_status='INVALID' WHERE normalized_email=?",
                           (normalized,))
                db.execute("""INSERT OR IGNORE INTO blacklist(email,normalized_email,reason,source,created_at)
                    VALUES(?,?,?,?,?)""", (draft["recipient"], normalized, "Permanent recipient rejection",
                                           f"email draft {draft_id}", stamp))
        raise MailSendError(f"{detail}: {type(exc).__name__}") from exc
    stamp = now_iso()
    with connect() as db:
        cursor = db.execute("""UPDATE email_drafts SET status='SENT',sent_at=?,updated_at=?
            WHERE id=? AND status='SENDING'""", (stamp, stamp, draft_id))
        if cursor.rowcount != 1:
            raise MailSendError("SMTP accepted the email, but its sending reservation could not be finalized.")
        db.execute("INSERT INTO email_events(draft_id,recipient,event_type,detail,created_at) VALUES(?,?,?,?,?)",
                   (draft_id, draft["recipient"], "SENT", "Sent after individual approval.", stamp))
        if draft.get("job_id"):
            db.execute("""INSERT INTO applications(job_id,status,applied_at,notes,updated_at)
                VALUES(?,'SENT',?,'Individual approved email sent.',?)
                ON CONFLICT(job_id) DO UPDATE SET status='SENT',
                applied_at=COALESCE(applications.applied_at,excluded.applied_at),updated_at=excluded.updated_at""",
                (draft["job_id"], stamp, stamp))
            db.execute("UPDATE jobs SET status='SENT' WHERE id=?", (draft["job_id"],))
    return {"draft_id": draft_id, "recipient": draft["recipient"], "sent_at": stamp}
