"""SQLite persistence, schema upgrades, backups, and small data access helpers."""
from __future__ import annotations
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import DB_PATH, ensure_directories

SCHEMA_VERSION = 6
SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS companies(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, domain TEXT, website TEXT, sector TEXT,
 careers_url TEXT, technology_related INTEGER, description TEXT, status TEXT DEFAULT 'DISCOVERED',
 source_url TEXT, discovered_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, company_id INTEGER REFERENCES companies(id),
 company TEXT NOT NULL, canonical_url TEXT NOT NULL UNIQUE, url TEXT NOT NULL, source_url TEXT,
 source_name TEXT, location TEXT, work_mode TEXT, employment_type TEXT, description TEXT,
 required_skills TEXT NOT NULL DEFAULT '[]', preferred_skills TEXT NOT NULL DEFAULT '[]',
 experience TEXT, education TEXT, deadline TEXT, posted_date TEXT, salary TEXT,
 application_method TEXT, application_url TEXT, categories TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'DISCOVERED',
 verified_at TEXT, discovered_at TEXT NOT NULL, last_checked_at TEXT);
CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_company_idx ON jobs(company_id);
CREATE TABLE IF NOT EXISTS contacts(
 id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies(id), company TEXT NOT NULL,
 name TEXT, email TEXT NOT NULL, normalized_email TEXT NOT NULL UNIQUE, title TEXT, phone TEXT,
 source_url TEXT, verification_status TEXT NOT NULL DEFAULT 'UNKNOWN',
 discovered_at TEXT NOT NULL, status TEXT DEFAULT 'ACTIVE');
CREATE TABLE IF NOT EXISTS resumes(
 id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, filename TEXT NOT NULL, text TEXT,
 skills TEXT NOT NULL DEFAULT '[]', category TEXT, scanned_at TEXT NOT NULL, available INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS projects(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT, technologies TEXT NOT NULL DEFAULT '[]',
 skills TEXT NOT NULL DEFAULT '[]', repository_url TEXT, features TEXT NOT NULL DEFAULT '[]',
 achievements TEXT NOT NULL DEFAULT '[]', categories TEXT NOT NULL DEFAULT '[]',
 verification_status TEXT NOT NULL DEFAULT 'UNVERIFIED', source_url TEXT);
CREATE TABLE IF NOT EXISTS skills(name TEXT PRIMARY KEY, aliases TEXT NOT NULL DEFAULT '[]', categories TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS job_matches(
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
 score REAL NOT NULL, experience_match REAL NOT NULL DEFAULT 50, matching_skills TEXT, missing_skills TEXT,
 missing_preferred_skills TEXT NOT NULL DEFAULT '[]', projects TEXT, best_resume TEXT,
 location_compatibility TEXT, eligibility_concerns TEXT, reason TEXT, matched_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS email_drafts(
 id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id), company_id INTEGER REFERENCES companies(id),
 contact_id INTEGER REFERENCES contacts(id), recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
 resume_path TEXT, source_links TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'AWAITING_APPROVAL',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, approved_at TEXT, approved_fingerprint TEXT,
 sent_at TEXT, rejection_reason TEXT);
CREATE INDEX IF NOT EXISTS drafts_status_idx ON email_drafts(status);
CREATE TABLE IF NOT EXISTS email_events(
 id INTEGER PRIMARY KEY, draft_id INTEGER REFERENCES email_drafts(id), recipient TEXT NOT NULL,
 event_type TEXT NOT NULL, detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS applications(
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id), status TEXT NOT NULL,
 applied_at TEXT, notes TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blacklist(
 id INTEGER PRIMARY KEY, email TEXT, normalized_email TEXT UNIQUE, domain TEXT,
 reason TEXT NOT NULL, source TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS search_history(
 id INTEGER PRIMARY KEY, query TEXT NOT NULL, source TEXT, result_count INTEGER DEFAULT 0,
 status TEXT, detail TEXT, searched_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS search_cache(
 query_key TEXT PRIMARY KEY, query_text TEXT NOT NULL, result_json TEXT NOT NULL,
 fetched_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS search_cache_expiry_idx ON search_cache(expires_at);
CREATE TABLE IF NOT EXISTS system_logs(
 id INTEGER PRIMARY KEY, level TEXT NOT NULL, message TEXT NOT NULL, context TEXT,
 created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS system_state(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schedules(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, next_run_at TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
 last_run_at TEXT, updated_at TEXT NOT NULL);
"""

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

class ClosingConnection(sqlite3.Connection):
    """SQLite's built-in context manager commits but does not close its connection."""
    def __exit__(self, exc_type, exc, traceback):
        try:
            return super().__exit__(exc_type, exc, traceback)
        finally:
            self.close()

def connect(path: Path | str | None = None) -> sqlite3.Connection:
    ensure_directories()
    db = sqlite3.connect(str(path or DB_PATH), timeout=20, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db

@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        db.execute("BEGIN")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise

def initialize(path: Path | str | None = None) -> None:
    with connect(path) as db:
        db.executescript(SCHEMA)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(job_matches)")}
        if "missing_preferred_skills" not in columns:
            db.execute("ALTER TABLE job_matches ADD COLUMN missing_preferred_skills TEXT NOT NULL DEFAULT '[]'")
        draft_columns = {row["name"] for row in db.execute("PRAGMA table_info(email_drafts)")}
        if "approved_fingerprint" not in draft_columns:
            db.execute("ALTER TABLE email_drafts ADD COLUMN approved_fingerprint TEXT")
        job_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        if "application_url" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN application_url TEXT")
        match_columns = {row["name"] for row in db.execute("PRAGMA table_info(job_matches)")}
        if "experience_match" not in match_columns:
            db.execute("ALTER TABLE job_matches ADD COLUMN experience_match REAL NOT NULL DEFAULT 50")
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (1, now_iso()))
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (2, now_iso()))
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (3, now_iso()))
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (4, now_iso()))
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (5, now_iso()))
        db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                   (SCHEMA_VERSION, now_iso()))

def backup(path: Path | str | None = None) -> Path:
    source = Path(path or DB_PATH)
    if not source.exists():
        initialize(source)
    target = source.with_name(f"{source.stem}.backup-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}{source.suffix}")
    with connect(source) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    return target

def log(level: str, message: str, context: dict[str, Any] | None = None) -> None:
    initialize()
    with connect() as db:
        db.execute("INSERT INTO system_logs(level,message,context,created_at) VALUES(?,?,?,?)",
                   (level.upper(), message, json.dumps(context or {}), now_iso()))

def set_state(key: str, value: str) -> None:
    with connect() as db:
        db.execute("INSERT INTO system_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) "
                   "DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (key, value, now_iso()))

def get_state(key: str, default: str = "") -> str:
    with connect() as db:
        row = db.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

def upsert_company(db: sqlite3.Connection, name: str, domain: str = "", website: str = "",
                   source_url: str = "") -> int:
    stamp = now_iso()
    normalized = (name or "").strip()
    existing = db.execute("SELECT id FROM companies WHERE lower(trim(name))=lower(trim(?)) LIMIT 1",
                          (normalized,)).fetchone() if normalized else None
    if existing:
        db.execute("""UPDATE companies SET domain=COALESCE(NULLIF(?,''),domain),
            website=COALESCE(NULLIF(?,''),website),source_url=COALESCE(NULLIF(?,''),source_url),
            updated_at=? WHERE id=?""", (domain, website, source_url, stamp, existing["id"]))
        return int(existing["id"])
    db.execute("INSERT INTO companies(name,domain,website,source_url,discovered_at,updated_at) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(name) DO UPDATE SET domain=COALESCE(NULLIF(excluded.domain,''),domain),"
               "website=COALESCE(NULLIF(excluded.website,''),website),updated_at=excluded.updated_at",
               (name.strip(), domain, website, source_url, stamp, stamp))
    return int(db.execute("SELECT id FROM companies WHERE name=?", (name.strip(),)).fetchone()["id"])

def canonicalize_url(url: str) -> str:
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit((url or "").strip())
    if not parts.scheme:
        return url.strip().rstrip("/").lower()
    host = (parts.hostname or "").lower()
    netloc = host + (f":{parts.port}" if parts.port and parts.port not in (80, 443) else "")
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")))
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))

def insert_job(job: Any, db: sqlite3.Connection | None = None) -> tuple[int, bool]:
    own = db is None
    connection = db or connect()
    try:
        company_id = upsert_company(connection, job.company, source_url=job.source_url)
        canonical = canonicalize_url(job.url)
        normalize = lambda value: " ".join(re.sub(r"[^a-z0-9+#.]+", " ",
                                                   (value or "").casefold()).split())
        title_key = normalize(job.title)
        location_key = normalize(job.location)
        if title_key and job.company:
            previous = connection.execute("SELECT id,title,location FROM jobs WHERE company_id=?",
                                          (company_id,)).fetchall()
            for candidate in previous:
                if normalize(candidate["title"]) == title_key and normalize(candidate["location"]) == location_key:
                    if own:
                        connection.commit()
                    return int(candidate["id"]), False
        cursor = connection.execute(
            """INSERT OR IGNORE INTO jobs(title,company_id,company,canonical_url,url,source_url,source_name,
            location,work_mode,employment_type,description,required_skills,preferred_skills,experience,
            education,deadline,posted_date,salary,application_method,application_url,categories,status,verified_at,discovered_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job.title, company_id, job.company, canonical, job.url, job.source_url, job.source_name,
             job.location, job.work_mode, job.employment_type, job.description,
             json.dumps(job.required_skills), json.dumps(job.preferred_skills), job.experience, job.education,
             job.deadline, job.posted_date, job.salary, job.application_method, job.application_url,
             json.dumps(job.categories), job.status, job.verified_at or None, job.discovered_at or now_iso()))
        if own:
            connection.commit()
        if cursor.rowcount:
            return int(cursor.lastrowid), True
        row = connection.execute("SELECT id FROM jobs WHERE canonical_url=?", (canonical,)).fetchone()
        return int(row["id"]), False
    except Exception:
        if own:
            connection.rollback()
        raise
    finally:
        if own:
            connection.close()

def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None
