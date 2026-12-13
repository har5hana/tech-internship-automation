from __future__ import annotations
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from config import EXPORTS_DIR, TIMEZONE, ensure_directories
from database import connect
from .analytics import overview

def morning_report(output=None) -> str:
    ensure_directories()
    with connect() as db:
        rows = db.execute("""SELECT j.*,m.score,m.matching_skills,m.missing_skills,m.missing_preferred_skills,m.projects,m.best_resume,
            m.reason FROM jobs j LEFT JOIN job_matches m ON m.job_id=j.id
            WHERE j.status IN ('VERIFIED','MATCHED','CONTACT_FOUND','DRAFTED','AWAITING_APPROVAL')
            ORDER BY COALESCE(m.score,0) DESC LIMIT 20""").fetchall()
        drafts = db.execute("SELECT id,recipient,subject,status FROM email_drafts WHERE status='AWAITING_APPROVAL'").fetchall()
    lines = [f"Internship preparation report - {datetime.now(ZoneInfo(TIMEZONE)):%Y-%m-%d %H:%M %Z}",
             "", "Overview", json.dumps(overview(), indent=2), "", "Top verified opportunities"]
    for row in rows:
        d = dict(row)
        lines += [f"- [{d.get('score') or 0}/100] {d['title']} — {d['company']} — {d.get('location') or 'location unknown'}",
                  f"  {d['url']}", f"  Resume: {d.get('best_resume') or 'none available'}"]
    lines += ["", "Drafts awaiting review"]
    lines += [f"- #{d['id']} {d['subject']} to {d['recipient']}" for d in drafts]
    lines += ["", "Search-result leads remain separate from verified openings; check the source before applying."]
    text = "\n".join(lines)
    target = output or EXPORTS_DIR / "morning_report.txt"
    target.write_text(text, encoding="utf-8")
    return text
