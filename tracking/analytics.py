from __future__ import annotations
from database import connect

def overview() -> dict[str, int]:
    with connect() as db:
        scalar = lambda sql: int(db.execute(sql).fetchone()[0])
        return {
            "total_jobs": scalar("SELECT COUNT(*) FROM jobs"),
            "companies": scalar("SELECT COUNT(*) FROM companies"),
            "relevant_jobs": scalar("SELECT COUNT(*) FROM jobs WHERE categories!='[]' AND status!='SKIPPED'"),
            "matched_jobs": scalar("SELECT COUNT(*) FROM job_matches m JOIN jobs j ON j.id=m.job_id "
                                    "WHERE j.status NOT IN ('SKIPPED','CLOSED','FAILED')"),
            "contacts": scalar("SELECT COUNT(*) FROM contacts"),
            "verified_contacts": scalar("SELECT COUNT(*) FROM contacts WHERE verification_status='VERIFIED'"),
            "pending_drafts": scalar("SELECT COUNT(*) FROM email_drafts WHERE status='AWAITING_APPROVAL'"),
            "sent": scalar("SELECT COUNT(*) FROM email_events WHERE event_type='SENT'"),
            "interviews": scalar("SELECT COUNT(*) FROM applications WHERE status='INTERVIEW'"),
            "rejections": scalar("SELECT COUNT(*) FROM applications WHERE status='REJECTED'"),
        }

def grouped(column: str) -> list[dict]:
    allowed = {"category": "j.categories", "location": "j.location", "company": "j.company",
               "status": "COALESCE(a.status,j.status)"}
    if column not in allowed:
        raise ValueError("Unsupported analytics group.")
    with connect() as db:
        rows = db.execute(f"SELECT {allowed[column]} AS label,COUNT(*) AS count FROM jobs j "
                          "LEFT JOIN applications a ON a.job_id=j.id GROUP BY label ORDER BY count DESC")
        return [dict(row) for row in rows]
