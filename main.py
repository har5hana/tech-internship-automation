from __future__ import annotations
import argparse
import json
import logging
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import config
import database
from config import DB_PATH, GLOBAL_PAUSE_FILE, LOGS_DIR, TIMEZONE, ensure_directories
from database import connect
from pipeline import (add_contact, discover_jobs, enrich_companies, export_jobs, find_contacts,
                     generate_drafts, generate_proactive_drafts, run_matching, run_pipeline,
                     scan_resumes, seed_reference_data, verify_job)
from tracking.analytics import overview
from tracking.reports import morning_report

def setup_logging() -> None:
    ensure_directories()
    level = getattr(logging, config.LOG_LEVEL, logging.INFO)
    logging.basicConfig(level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOGS_DIR / "application.log", encoding="utf-8")])

def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Local-first technology internship discovery and application tracker.")
    commands = root.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="Initialize local storage, seed verified profile facts, and scan resume folder.")
    discover = commands.add_parser("discover", help="Find public search-result leads and official ATS board listings.")
    discover.add_argument("--all-roles", action="store_true")
    discover.add_argument("--role")
    discover.add_argument("--location")
    discover.add_argument("--max-queries", type=int, default=config.MAX_SEARCH_QUERIES)

    commands.add_parser("enrich", help="Infer company domains and search only for explicitly public contact details.")
    resumes = commands.add_parser("resumes", help="Resume tools")
    resumes_sub = resumes.add_subparsers(dest="resumes_command", required=True)
    resumes_sub.add_parser("scan", help="Extract text and skills from available PDFs; report missing categories.")
    commands.add_parser("match", help="Match and rank discovered relevant listings.")
    drafts = commands.add_parser("drafts", help="Email draft tools")
    drafts_sub = drafts.add_subparsers(dest="drafts_command", required=True)
    drafts_generate = drafts_sub.add_parser("generate", help="Prepare drafts only for verified live listings and public contacts.")
    drafts_generate.add_argument("--limit", type=int, default=100)
    drafts_generate.add_argument("--proactive", action="store_true",
                                 help="Also draft inquiries where no verified active listing exists.")
    preview = commands.add_parser("preview", help="Preview saved drafts.")
    preview.add_argument("--id", type=int)
    commands.add_parser("approvals", help="List drafts awaiting human approval.")
    approve = commands.add_parser("approve", help="Approve one specific email draft.")
    approve.add_argument("--id", type=int, required=True)
    reject = commands.add_parser("reject", help="Reject one specific email draft.")
    reject.add_argument("--id", type=int, required=True)
    reject.add_argument("--reason", default="")
    verify_contact = commands.add_parser("verify-contact", help="Record that you manually checked a public contact source.")
    verify_contact.add_argument("--id", type=int, required=True)
    verify_contact.add_argument("--source-url", required=True)
    verify_job_cmd = commands.add_parser("verify-job", help="Recheck one direct listing page before drafting.")
    verify_job_cmd.add_argument("--id", type=int, required=True)
    send = commands.add_parser("send", help="Send an individually approved, manually verified contact email.")
    send.add_argument("--id", type=int, required=True)
    commands.add_parser("smtp-check", help="Verify Gmail SMTP authentication without sending a message.")
    commands.add_parser("stats", help="Display local pipeline counts.")
    export_cmd = commands.add_parser("export", help="Export saved job records.")
    export_cmd.add_argument("--format", choices=("csv", "json"), default="csv")
    report = commands.add_parser("report", help="Generate a morning review report.")
    report.add_argument("--morning", action="store_true")
    commands.add_parser("pipeline", help="Run the complete online preparation pipeline.")
    commands.add_parser("pause", help="Pause processing and sending immediately.")
    commands.add_parser("resume", help="Resume processing after a pause.")
    unsub = commands.add_parser("unsubscribe", help="Add an address/domain to the opt-out suppression list.")
    unsub.add_argument("--email", required=True)
    unsub.add_argument("--reason", default="User opt-out")
    bounce = commands.add_parser("bounce", help="Record an asynchronous bounce and suppress the recipient.")
    bounce.add_argument("--id", type=int, required=True)
    bounce.add_argument("--detail", default="Delivery bounced")
    contact = commands.add_parser("contact", help="Manage manually sourced public contacts.")
    contact_sub = contact.add_subparsers(dest="contact_command", required=True)
    add = contact_sub.add_parser("add", help="Add a publicly listed address; guessed addresses are rejected by policy.")
    add.add_argument("--company", required=True); add.add_argument("--email", required=True)
    add.add_argument("--name", default=""); add.add_argument("--title", default="")
    add.add_argument("--source-url", required=True); add.add_argument("--phone", default="")
    commands.add_parser("dashboard", help="Start the local Streamlit dashboard.")
    schedule = commands.add_parser("schedule", help="Run durable overnight preparation (default 2:00 AM IST).")
    schedule.add_argument("--hour", type=int, choices=range(24), default=2)
    schedule.add_argument("--once", action="store_true", help="Run the preparation pipeline once now and exit.")
    commands.add_parser("demo", help="Run offline fixture discovery/matching/draft generation in a temporary database.")
    commands.add_parser("backup", help="Create a timestamped SQLite backup.")
    track = commands.add_parser("track", help="Update one job's application-pipeline status.")
    track.add_argument("--job-id", type=int, required=True)
    track.add_argument("--status", choices=("DISCOVERED", "VERIFIED", "MATCHED", "CONTACT_FOUND",
        "DRAFTED", "AWAITING_APPROVAL", "APPROVED", "SENT", "APPLIED", "INTERVIEW", "REJECTED",
        "CLOSED", "SKIPPED", "FAILED", "UNSUBSCRIBED"), required=True)
    track.add_argument("--notes", default="")
    return root

def initialize() -> None:
    ensure_directories()
    database.initialize()
    seed_reference_data()
    scan = scan_resumes()
    print(f"Initialized: {DB_PATH}")
    print(f"Available resumes: {len(scan['resumes'])}; missing categories: {', '.join(scan['report']['coverage_gaps']) or 'none'}")

def command_demo() -> None:
    """Offline sample exercise isolated from the user's real SQLite database."""
    import tempfile
    from models import Job
    from pipeline import run_matching
    from database import insert_job
    with tempfile.TemporaryDirectory(prefix="tia-offline-demo-") as temp:
        demo_db = Path(temp) / "demo.sqlite3"
        database.initialize(demo_db)
        with connect(demo_db) as db:
            job = Job(title="Software Engineering Intern", company="Example Test Systems",
                      url="https://jobs.example.com/test-role", source_url="https://jobs.example.com/test-role",
                      source_name="OFFLINE TEST FIXTURE", location="Pune, India",
                      description="OFFLINE TEST FIXTURE. Internship using Python, React and REST APIs.",
                      required_skills=["Python", "React", "REST APIs"], categories=["software", "full_stack"],
                      status="VERIFIED")
            job_id, _ = insert_job(job, db)
            company_id = db.execute("SELECT company_id FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
            db.execute("""INSERT INTO contacts(company_id,company,name,email,normalized_email,title,source_url,
                verification_status,discovered_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                (company_id, "Example Test Systems", "Alex Example", "alex.recruiter@example.com",
                 "alex.recruiter@example.com", "TEST Recruiter", "https://example.com/test-contact",
                 "PUBLICLY_LISTED_UNVERIFIED", database.now_iso()))
        # A deliberately isolated local match run, never connected to actual mail delivery.
        with connect(demo_db) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            jobdata = dict(row)
            for key in ("categories", "required_skills", "preferred_skills"):
                jobdata[key] = json.loads(jobdata[key] or "[]")
            from matching.job_matcher import match_job
            from matching.resume_parser import ResumeParser
            parsed = ResumeParser().scan()
            result = match_job(jobdata, parsed["resumes"])
            db.execute("""INSERT INTO job_matches(job_id,score,matching_skills,missing_skills,missing_preferred_skills,
                projects,best_resume,location_compatibility,eligibility_concerns,reason,matched_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (job_id, result.score, json.dumps(result.matching_skills), json.dumps(result.missing_skills),
                 json.dumps(result.missing_preferred_skills),
                 json.dumps(result.projects), result.best_resume, result.location_compatibility,
                 json.dumps(result.eligibility_concerns), result.reason, database.now_iso()))
            contact = dict(db.execute("SELECT * FROM contacts").fetchone())
            from outreach.email_generator import generate_email
            draft = generate_email(jobdata, contact)
            db.execute("""INSERT INTO email_drafts(job_id,company_id,contact_id,recipient,subject,body,resume_path,
                source_links,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (job_id, company_id, contact["id"], draft["recipient"], draft["subject"], draft["body"],
                 "", json.dumps(draft["source_links"]), "AWAITING_APPROVAL", database.now_iso(), database.now_iso()))
        print("Offline fixture run completed in a temporary database.")
        print(f"Sample lead matched: {result.score}/100; matching skills: {', '.join(result.matching_skills)}")
        print(f"Sample draft generated for fictional recipient: {draft['recipient']}")
        print("No real records were changed and no email was sent.")

def run_schedule(hour: int, once: bool) -> None:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(TIMEZONE)
    if once:
        print(json.dumps(run_pipeline(), indent=2, default=str)); return
    with connect() as db:
        row = db.execute("SELECT * FROM schedules WHERE name='nightly-pipeline'").fetchone()
    if row:
        next_run = datetime.fromisoformat(row["next_run_at"])
    else:
        now = datetime.now(tz)
        next_run = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        with connect() as db:
            db.execute("INSERT INTO schedules(name,next_run_at,enabled,updated_at) VALUES(?,?,1,?)",
                       ("nightly-pipeline", next_run.isoformat(), database.now_iso()))
    print(f"Nightly pipeline is scheduled for {next_run.isoformat()} ({TIMEZONE}). Ctrl+C stops the local scheduler.")
    while True:
        if GLOBAL_PAUSE_FILE.exists() or database.get_state("paused", "0") == "1":
            time.sleep(30); continue
        now = datetime.now(tz)
        if now >= next_run:
            try:
                print(json.dumps(run_pipeline(), indent=2, default=str))
            except Exception:
                logging.exception("Scheduled preparation failed; the next run remains scheduled.")
            next_run = datetime.now(tz).replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=1)
            with connect() as db:
                db.execute("UPDATE schedules SET last_run_at=?,next_run_at=?,updated_at=? WHERE name='nightly-pipeline'",
                           (database.now_iso(), next_run.isoformat(), database.now_iso()))
            print(f"Next local run: {next_run.isoformat()}")
        time.sleep(20)

def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    setup_logging()
    try:
        if args.command == "init":
            initialize()
        elif args.command == "demo":
            command_demo()
        else:
            ensure_directories()
            database.initialize()
            if args.command == "discover":
                if args.max_queries < 1 or args.max_queries > 500:
                    raise ValueError("--max-queries must be between 1 and 500.")
                print(json.dumps(discover_jobs(args.role, args.location, args.all_roles, args.max_queries), indent=2))
            elif args.command == "enrich":
                print(json.dumps({"companies": enrich_companies(), "contacts": find_contacts()}, indent=2))
            elif args.command == "resumes":
                result = scan_resumes()
                print(json.dumps(result["report"], indent=2))
            elif args.command == "match":
                print(json.dumps(run_matching(), indent=2))
            elif args.command == "drafts":
                result = generate_drafts(args.limit)
                if args.proactive:
                    result["proactive"] = generate_proactive_drafts(min(args.limit, 20))
                print(json.dumps(result, indent=2))
            elif args.command == "preview":
                with connect() as db:
                    sql = "SELECT * FROM email_drafts WHERE id=?" if args.id else "SELECT * FROM email_drafts ORDER BY id DESC"
                    rows = db.execute(sql, (args.id,) if args.id else ()).fetchall()
                if args.id and not rows:
                    raise ValueError(f"Draft {args.id} was not found.")
                from outreach.preview_generator import render_preview
                for row in rows:
                    item = dict(row); item["source_links"] = json.loads(item.get("source_links") or "[]")
                    print(render_preview(item))
            elif args.command == "approvals":
                from mailer.approval_manager import pending_drafts
                for d in pending_drafts():
                    print(f"#{d['id']} | {d.get('job_title')} | {d['recipient']} | {d['subject']}")
                if not pending_drafts(): print("No drafts are awaiting approval.")
            elif args.command == "approve":
                from mailer.approval_manager import approve_draft
                approve_draft(args.id); print(f"Draft {args.id} approved individually.")
            elif args.command == "reject":
                from mailer.approval_manager import reject_draft
                reject_draft(args.id, args.reason); print(f"Draft {args.id} rejected.")
            elif args.command == "verify-contact":
                from mailer.approval_manager import mark_contact_verified
                mark_contact_verified(args.id, args.source_url); print(f"Contact {args.id} marked manually verified.")
            elif args.command == "verify-job":
                print("Verified and active." if verify_job(args.id) else "Could not verify as a live relevant listing; no draft will be prepared.")
            elif args.command == "send":
                from mailer.smtp_client import send_approved
                print(json.dumps(send_approved(args.id), indent=2))
            elif args.command == "smtp-check":
                from mailer.smtp_client import verify_connection
                verify_connection(); print("Gmail SMTP authentication succeeded; no message was sent.")
            elif args.command == "stats":
                print(json.dumps(overview(), indent=2))
            elif args.command == "export":
                print(export_jobs(args.format))
            elif args.command == "report":
                print(morning_report())
            elif args.command == "pipeline":
                print(json.dumps(run_pipeline(), indent=2, default=str))
            elif args.command == "pause":
                GLOBAL_PAUSE_FILE.write_text("Paused by user.\n", encoding="utf-8")
                database.set_state("paused", "1"); print("Processing and sending paused.")
            elif args.command == "resume":
                GLOBAL_PAUSE_FILE.unlink(missing_ok=True)
                database.set_state("paused", "0"); print("Processing and sending resumed.")
            elif args.command == "unsubscribe":
                from mailer.unsubscribe_manager import unsubscribe
                unsubscribe(args.email, args.reason); print(f"Suppressed {args.email} and its domain.")
            elif args.command == "bounce":
                from mailer.event_manager import record_bounce
                record_bounce(args.id, args.detail); print(f"Bounce recorded for draft {args.id}; recipient suppressed.")
            elif args.command == "contact":
                contact_id = add_contact(args.company, args.email, args.name, args.title, args.source_url, args.phone)
                print(f"Publicly listed contact added as #{contact_id}; manually verify the cited source before sending.")
            elif args.command == "dashboard":
                app = Path(__file__).parent / "dashboard" / "app.py"
                return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app), "--server.headless=true"])
            elif args.command == "schedule":
                run_schedule(args.hour, args.once)
            elif args.command == "backup":
                print(database.backup())
            elif args.command == "track":
                from tracking.application_tracker import update_application
                update_application(args.job_id, args.status, args.notes)
                print(f"Job {args.job_id} application status set to {args.status}.")
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
