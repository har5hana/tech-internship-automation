from __future__ import annotations
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from config import (APPROVAL_MAX_AGE_DAYS, BUSINESS_HOURS_END, BUSINESS_HOURS_START, DEFAULT_DAILY_EMAIL_CAP,
                    GLOBAL_PAUSE_FILE, MIN_EMAIL_DELAY_SECONDS, TIMEZONE)
from database import connect, now_iso
from enrichment.email_validator import validate_email
from mailer.draft_integrity import content_fingerprint

class SafetyError(RuntimeError):
    pass

def _local_time(now: datetime | None = None) -> datetime:
    current = now or datetime.now(ZoneInfo(TIMEZONE))
    return current.astimezone(ZoneInfo(TIMEZONE))

def _check_pause(db) -> None:
    if GLOBAL_PAUSE_FILE.exists():
        raise SafetyError("Sending is paused. Resume processing before sending.")
    row = db.execute("SELECT value FROM system_state WHERE key='paused'").fetchone()
    if row and row["value"] == "1":
        raise SafetyError("Sending is paused. Resume processing before sending.")

def _validate_draft(db, draft_id: int, local_now: datetime) -> dict:
    if local_now.weekday() >= 5 or not (BUSINESS_HOURS_START <= local_now.hour < BUSINESS_HOURS_END):
        raise SafetyError(f"Sending is allowed Monday-Friday {BUSINESS_HOURS_START}:00-{BUSINESS_HOURS_END}:00 IST.")
    draft = db.execute("""SELECT d.*,c.name AS contact_name,c.verification_status,
        c.source_url AS contact_source,c.status AS contact_status,c.normalized_email AS contact_email,
        c.company_id AS contact_company_id,COALESCE(j.company_id,d.company_id) AS company_id,
        j.company AS company_name,j.status AS job_status FROM email_drafts d
        LEFT JOIN contacts c ON c.id=d.contact_id LEFT JOIN jobs j ON j.id=d.job_id
        WHERE d.id=?""", (draft_id,)).fetchone()
    if not draft:
        raise SafetyError(f"Draft {draft_id} was not found.")
    if draft["status"] != "APPROVED":
        raise SafetyError("The draft must be individually approved before sending.")
    if draft["approved_at"]:
        approved_at = datetime.fromisoformat(draft["approved_at"])
        if approved_at.tzinfo is None:
            approved_at = approved_at.replace(tzinfo=ZoneInfo("UTC"))
        if local_now.astimezone(ZoneInfo("UTC")) - approved_at.astimezone(ZoneInfo("UTC")) > timedelta(days=APPROVAL_MAX_AGE_DAYS):
            raise SafetyError(f"This approval expired after {APPROVAL_MAX_AGE_DAYS} days; review and approve the draft again.")
    if not draft["approved_fingerprint"] or content_fingerprint(dict(draft)) != draft["approved_fingerprint"]:
        raise SafetyError("The approved recipient, content, or resume changed; approve the final draft again.")
    if draft["job_id"] and draft["job_status"] in {"CLOSED", "SKIPPED", "FAILED"}:
        raise SafetyError("This job is no longer an active opportunity; do not send its approved draft.")
    recipient = draft["recipient"]
    if not validate_email(recipient):
        raise SafetyError("Recipient address is missing or has invalid syntax.")
    normalized = recipient.strip().casefold()
    domain = normalized.rsplit("@", 1)[-1]
    suppressed = db.execute("SELECT 1 FROM blacklist WHERE normalized_email=? OR domain=? LIMIT 1",
                            (normalized, domain)).fetchone()
    if suppressed:
        raise SafetyError("Recipient or domain is on the opt-out/blacklist.")
    if not draft["contact_id"] or draft["verification_status"] != "VERIFIED":
        raise SafetyError("A contact must be manually verified against its public source before sending.")
    if draft["contact_email"] != normalized:
        raise SafetyError("The recipient must match the manually verified contact address.")
    if draft["contact_company_id"] != draft["company_id"]:
        raise SafetyError("The contact and opening must belong to the same company.")
    if not draft["contact_source"] or draft["contact_status"] != "ACTIVE":
        raise SafetyError("Contact has no usable public source or is inactive.")
    duplicate = db.execute("SELECT 1 FROM email_events WHERE lower(recipient)=lower(?) AND event_type='SENT' LIMIT 1",
                           (recipient,)).fetchone()
    if duplicate:
        raise SafetyError("This address has already received a message from this workspace.")
    company_sent = db.execute("""SELECT 1 FROM email_events e JOIN email_drafts x ON e.draft_id=x.id
        LEFT JOIN jobs j ON x.job_id=j.id WHERE COALESCE(j.company_id,x.company_id)=?
        AND e.event_type='SENT' LIMIT 1""", (draft["company_id"],)).fetchone()
    if company_sent:
        raise SafetyError("A contact at this company has already been emailed.")
    other_sending = db.execute("SELECT id FROM email_drafts WHERE status='SENDING' AND id<>? LIMIT 1",
                               (draft_id,)).fetchone()
    if other_sending:
        raise SafetyError("Another email is currently being sent; wait for it to finish.")
    cap_row = db.execute("SELECT value FROM system_state WHERE key='daily_email_cap'").fetchone()
    cap = int(cap_row["value"]) if cap_row else DEFAULT_DAILY_EMAIL_CAP
    utc_now = local_now.astimezone(ZoneInfo("UTC"))
    local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = local_start.astimezone(ZoneInfo("UTC")).isoformat()
    sent_today = db.execute("""SELECT COUNT(*) FROM email_events
        WHERE event_type='SENT' AND created_at>=?""", (start,)).fetchone()[0]
    reserved_today = db.execute("""SELECT COUNT(*) FROM email_drafts
        WHERE status='SENDING' AND updated_at>=?""", (start,)).fetchone()[0]
    if sent_today + reserved_today >= cap:
        raise SafetyError(f"Daily email cap ({cap}) has been reached.")
    last_sent = db.execute("SELECT created_at AS stamp FROM email_events WHERE event_type='SENT' "
                           "ORDER BY created_at DESC LIMIT 1").fetchone()
    last_claim = db.execute("SELECT updated_at AS stamp FROM email_drafts WHERE status='SENDING' "
                            "ORDER BY updated_at DESC LIMIT 1").fetchone()
    previous = max((row["stamp"] for row in (last_sent, last_claim) if row),
                   default=None)
    if previous:
        previous_at = datetime.fromisoformat(previous)
        if (utc_now - previous_at).total_seconds() < MIN_EMAIL_DELAY_SECONDS:
            raise SafetyError(f"Wait at least {MIN_EMAIL_DELAY_SECONDS} seconds between messages.")
    return dict(draft)

def check_send_allowed(draft_id: int, now: datetime | None = None) -> dict:
    local_now = _local_time(now)
    with connect() as db:
        _check_pause(db)
        return _validate_draft(db, draft_id, local_now)

def reserve_send(draft_id: int, now: datetime | None = None) -> dict:
    """Atomically claim the approved draft so concurrent CLI/dashboard sends cannot duplicate it."""
    local_now = _local_time(now)
    utc_stamp = local_now.astimezone(ZoneInfo("UTC"))
    stale_before = (utc_stamp - timedelta(minutes=15)).isoformat()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _check_pause(db)
        # A crashed process must not hold the global send lock forever. Stale claims
        # become FAILED and require a fresh review; they are never retried silently.
        db.execute("""UPDATE email_drafts SET status='FAILED',updated_at=?,
            rejection_reason='Interrupted during send; review and prepare a new draft.'
            WHERE status='SENDING' AND updated_at<?""", (now_iso(), stale_before))
        _check_pause(db)
        draft = _validate_draft(db, draft_id, local_now)
        cursor = db.execute("""UPDATE email_drafts SET status='SENDING',updated_at=?
            WHERE id=? AND status='APPROVED' AND approved_fingerprint=?""",
            (now_iso(), draft_id, draft["approved_fingerprint"]))
        if cursor.rowcount != 1:
            raise SafetyError("The draft changed while preparing to send; review and approve it again.")
        draft["status"] = "SENDING"
        return draft

def release_send(draft_id: int, reason: str) -> None:
    """Release a claimed draft after a pre-SMTP local failure; require another approval."""
    with connect() as db:
        db.execute("""UPDATE email_drafts SET status='AWAITING_APPROVAL',approved_at=NULL,
            approved_fingerprint=NULL,rejection_reason=?,updated_at=? WHERE id=? AND status='SENDING'""",
            (reason[:500], now_iso(), draft_id))

def next_business_time(moment: datetime | None = None) -> datetime:
    current = _local_time(moment)
    candidate = current.replace(minute=0, second=0, microsecond=0)
    if current.minute or current.second or current.microsecond:
        candidate += timedelta(hours=1)
    while candidate.weekday() >= 5:
        candidate = (candidate + timedelta(days=1)).replace(hour=BUSINESS_HOURS_START)
    if candidate.hour < BUSINESS_HOURS_START:
        candidate = candidate.replace(hour=BUSINESS_HOURS_START)
    elif candidate.hour >= BUSINESS_HOURS_END:
        candidate = (candidate + timedelta(days=1)).replace(hour=BUSINESS_HOURS_START)
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
    return candidate
