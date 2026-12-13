from __future__ import annotations
from database import connect, now_iso

ALLOWED_STATUSES = {"DISCOVERED", "VERIFIED", "MATCHED", "CONTACT_FOUND", "DRAFTED",
                    "AWAITING_APPROVAL", "APPROVED", "SENT", "APPLIED", "INTERVIEW",
                    "REJECTED", "CLOSED", "SKIPPED", "FAILED", "UNSUBSCRIBED"}

def update_application(job_id: int, status: str, notes: str = "") -> None:
    status = status.upper()
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Unknown status '{status}'.")
    stamp = now_iso()
    applied_at = stamp if status in {"APPLIED", "SENT"} else None
    with connect() as db:
        exists = db.execute("SELECT id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not exists:
            raise ValueError(f"Job {job_id} was not found.")
        db.execute("""INSERT INTO applications(job_id,status,applied_at,notes,updated_at) VALUES(?,?,?,?,?)
            ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,
            applied_at=COALESCE(applications.applied_at,excluded.applied_at),
            notes=CASE WHEN excluded.notes='' THEN applications.notes ELSE excluded.notes END,
            updated_at=excluded.updated_at""", (job_id, status, applied_at, notes, stamp))
        db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
