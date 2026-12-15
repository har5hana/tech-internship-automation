"""Resumable orchestration for discovery, matching, enrichment, and draft preparation."""
from __future__ import annotations
import csv
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from config import (EXPORTS_DIR, GLOBAL_PAUSE_FILE, MAX_COMPANIES_PER_ENRICH_RUN, MAX_SEARCH_QUERIES,
                    SEARCH_BACKENDS,
                    ensure_directories, load_projects, load_skills)
from database import connect, get_state, insert_job, now_iso, set_state, upsert_company
from discovery.ats_job_search import PublicATSSearch
from discovery.career_page_scraper import CareerPageScraper
from discovery.company_discovery import official_domain
from discovery.deduplication import deduplicate
from discovery.job_board_search import JobBoardSearch, build_queries
from discovery.job_classifier import is_relevant
from discovery.jobicy_search import JobicySearch
from enrichment.company_classifier import classify_company
from enrichment.domain_extractor import domain_from_url
from enrichment.email_validator import normalize_email, validate_email
from matching.job_matcher import match_job
from matching.resume_parser import ResumeParser
from outreach.email_generator import generate_email
from tracking.reports import morning_report

logger = logging.getLogger(__name__)

def ensure_processing_allowed() -> None:
    if GLOBAL_PAUSE_FILE.exists() or get_state("paused", "0") == "1":
        raise RuntimeError("Processing is paused. Run 'python main.py resume' before continuing.")

def seed_reference_data() -> None:
    with connect() as db:
        for project in load_projects():
            db.execute("""INSERT INTO projects(name,description,technologies,skills,repository_url,features,
                achievements,categories,verification_status,source_url) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET description=excluded.description,
                technologies=excluded.technologies,skills=excluded.skills,repository_url=excluded.repository_url,
                features=excluded.features,achievements=excluded.achievements,categories=excluded.categories,
                verification_status=excluded.verification_status,source_url=excluded.source_url""",
                (project["name"], project.get("description", ""), json.dumps(project.get("technologies", [])),
                 json.dumps(project.get("skills", [])), project.get("repository_url", ""),
                 json.dumps(project.get("features", [])), json.dumps(project.get("achievements", [])),
                 json.dumps(project.get("categories", [])), project.get("verification_status", "UNVERIFIED"),
                 project.get("source_url", "")))
        for item in load_skills().get("skills", []):
            db.execute("INSERT OR IGNORE INTO skills(name,aliases,categories) VALUES(?,?,?)",
                       (item["name"], json.dumps(item.get("aliases", [])), json.dumps(item.get("categories", []))))
    blacklist_path = Path(__file__).parent / "data" / "blacklist.csv"
    if blacklist_path.exists():
        with blacklist_path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                email = (row.get("email") or "").strip()
                normalized = normalize_email(email) if email else ""
                domain = (row.get("domain") or (email.rsplit("@", 1)[-1] if "@" in email else "")).strip().casefold()
                if not normalized and not domain:
                    continue
                with connect() as db:
                    db.execute("""INSERT OR IGNORE INTO blacklist(email,normalized_email,domain,reason,source,created_at)
                        VALUES(?,?,?,?,?,?)""", (email, normalized or None, domain or None,
                        row.get("reason") or "Imported local suppression", row.get("source") or "blacklist.csv", now_iso()))

def scan_resumes() -> dict:
    result = ResumeParser().scan()
    with connect() as db:
        db.execute("DELETE FROM resumes")
        for resume in result["resumes"]:
            db.execute("""INSERT INTO resumes(path,filename,text,skills,category,scanned_at,available)
                VALUES(?,?,?,?,?,?,1)""", (resume["path"], resume["filename"], resume["text"],
                json.dumps(resume["skills"]), resume["category"], resume["scanned_at"]))
        for item in result["report"]["missing"]:
            path = str((Path(__file__).parent / "resumes" / item["filename"]).resolve())
            db.execute("""INSERT INTO resumes(path,filename,text,skills,category,scanned_at,available)
                VALUES(?,?,NULL,'[]',?,?,0) ON CONFLICT(path) DO UPDATE SET available=0,scanned_at=excluded.scanned_at""",
                (path, item["filename"], item["category"], now_iso()))
    return result

def discover_jobs(role: str | None = None, location: str | None = None,
                  all_roles: bool = False, max_queries: int = MAX_SEARCH_QUERIES,
                  searcher: JobBoardSearch | None = None) -> dict:
    ensure_processing_allowed()
    engine = (searcher or JobBoardSearch()).engine
    searcher = searcher or JobBoardSearch(engine)
    queries = build_queries(role, location, all_roles, max_queries)
    found = []
    handles_urls = []
    resolve_url = getattr(engine, "resolve_result_url", None)
    for query, results in engine.search_many(queries):
        for result in results:
            from discovery.job_extractor import search_result_to_job
            job = search_result_to_job(result, query, resolve_url=resolve_url)
            if job and is_relevant(job.title, job.description):
                found.append(job)
                handles_urls.append(job.url)
        # Commit and close before the next remote search so the cache writer
        # never waits behind a transaction held across network I/O.
        with connect() as db:
            db.execute("INSERT INTO search_history(query,source,result_count,status,detail,searched_at) "
                       "VALUES(?,?,?,?,?,?)",
                       (query, "DDGS", len(results), "OK" if results else "EMPTY",
                        SEARCH_BACKENDS, now_iso()))
    jobicy_jobs = JobicySearch().fetch()
    jobicy_added = 0
    for job in jobicy_jobs:
        if (is_relevant(job.title, job.description)
                and (not role or role in job.categories)
                and JobicySearch.supports_location(job, location)):
            found.append(job)
            jobicy_added += 1
    with connect() as db:
        db.execute("INSERT INTO search_history(query,source,result_count,status,detail,searched_at) "
                   "VALUES(?,?,?,?,?,?)",
                   ("APAC internships", "Jobicy public API", jobicy_added,
                    "OK" if jobicy_added else "EMPTY", "https://jobicy.com/jobs-rss-feed", now_iso()))
    ats_jobs = PublicATSSearch().fetch(handles_urls)
    found.extend(job for job in ats_jobs if is_relevant(job.title, job.description))
    records = deduplicate([job.__dict__ for job in found])
    added, duplicates = 0, 0
    for record in records:
        from models import Job
        job = Job(**{k: v for k, v in record.items() if k in Job.__dataclass_fields__})
        _, created = insert_job(job)
        added += int(created)
        duplicates += int(not created)
    return {"queries": len(queries), "leads_found": len(found), "added": added, "duplicates": duplicates}

def verify_job(job_id: int, ats_searcher: PublicATSSearch | None = None,
               scraper: CareerPageScraper | None = None) -> bool:
    ensure_processing_allowed()
    with connect() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise ValueError(f"Job {job_id} was not found.")
    ats_searcher = ats_searcher or PublicATSSearch()
    inspect_ats = getattr(ats_searcher, "inspect_url", None)
    checked, verified = inspect_ats(row["url"]) if callable(inspect_ats) else (False, None)
    if checked and not verified:
        with connect() as db:
            db.execute("UPDATE jobs SET status='CLOSED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
        return False
    if not checked:
        scraper = scraper or CareerPageScraper()
        verified = scraper.inspect_job(row["url"], row["source_url"])
        if getattr(scraper, "last_status", 0) in (404, 410):
            with connect() as db:
                db.execute("UPDATE jobs SET status='CLOSED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
            return False
    if not verified:
        with connect() as db:
            db.execute("UPDATE jobs SET status='DISCOVERED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
        return False
    if not is_relevant(verified.title, verified.description):
        with connect() as db:
            db.execute("UPDATE jobs SET status='SKIPPED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
        return False
    closed_signals = (
        "this job is no longer accepting applications", "position has been filled",
        "job opening is closed", "this role is closed", "vacancy has been filled",
        "job has expired", "applications are closed", "no longer available",
        "not accepting applications",
    )
    if any(signal in f"{verified.title} {verified.description}".casefold() for signal in closed_signals):
        with connect() as db:
            db.execute("UPDATE jobs SET status='CLOSED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
        return False
    if verified.deadline:
        try:
            until = datetime.fromisoformat(verified.deadline.replace("Z", "+00:00"))
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until < datetime.now(timezone.utc):
                with connect() as db:
                    db.execute("UPDATE jobs SET status='CLOSED',last_checked_at=? WHERE id=?", (now_iso(), job_id))
                return False
        except (TypeError, ValueError):
            pass
    with connect() as db:
        db.execute("""UPDATE jobs SET title=?,company=?,location=?,work_mode=?,employment_type=?,description=?,
            required_skills=?,preferred_skills=?,experience=?,education=?,deadline=?,posted_date=?,salary=?,
            application_url=?,categories=?,status='VERIFIED',verified_at=?,last_checked_at=? WHERE id=?""",
            (verified.title, verified.company or row["company"], verified.location, verified.work_mode,
             verified.employment_type, verified.description, json.dumps(verified.required_skills),
             json.dumps(verified.preferred_skills), verified.experience, verified.education, verified.deadline,
             verified.posted_date, verified.salary, verified.application_url,
             json.dumps(verified.categories), now_iso(), now_iso(), job_id))
    return True

def enrich_companies(limit: int = MAX_COMPANIES_PER_ENRICH_RUN) -> dict:
    ensure_processing_allowed()
    from bs4 import BeautifulSoup
    from discovery.search_engine import SearchEngine
    search_engine = SearchEngine()
    scraper = CareerPageScraper()
    with connect() as db:
        rows = db.execute("SELECT * FROM companies WHERE status!='SKIPPED' ORDER BY updated_at LIMIT ?", (limit,)).fetchall()
    enriched = 0
    for row in rows:
        domain = row["domain"] or ""
        evidence = row["source_url"] or ""
        if not domain and evidence:
            domain = official_domain(evidence)
        description = row["description"] or ""
        website_verified = False
        if domain and not description:
            status, html = scraper.fetch(f"https://{domain}")
            if status == 200:
                soup = BeautifulSoup(html, "lxml")
                meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
                description = (meta.get("content", "").strip() if meta else "")[:1500]
                website_verified = True
        sector = classify_company(row["name"], description, domain)
        careers_url = row["careers_url"] or ""
        if domain and not careers_url:
            for result in search_engine.search(f'site:{domain} careers jobs internship', limit=6):
                candidate_url = result.get("href") or result.get("url") or ""
                candidate_domain = domain_from_url(candidate_url)
                path = candidate_url.lower()
                if candidate_domain == domain and any(word in path for word in ("career", "job", "intern")):
                    careers_url = candidate_url
                    break
        with connect() as db:
            db.execute("""UPDATE companies SET domain=COALESCE(NULLIF(domain,''),?),website=COALESCE(NULLIF(website,''),?),
                careers_url=COALESCE(NULLIF(careers_url,''),?),
                description=COALESCE(NULLIF(description,''),?),
                sector=COALESCE(NULLIF(sector,''),?),technology_related=COALESCE(technology_related,?),
                status=CASE WHEN ? THEN 'VERIFIED' ELSE status END,
                updated_at=? WHERE id=?""",
                (domain, f"https://{domain}" if domain else "", careers_url, description, sector["sector"],
                 int(sector["technology_related"]) if sector["technology_related"] is not None else None,
                 int(website_verified), now_iso(), row["id"]))
        enriched += 1
    return {"companies_processed": len(rows), "companies_updated": enriched,
            "note": "Domain inference is a lead only; verify the official site before relying on it."}

def add_contact(company: str, email: str, name: str = "", title: str = "",
                source_url: str = "", phone: str = "") -> int:
    if not validate_email(email):
        raise ValueError("The email address has invalid syntax.")
    if not source_url.startswith(("http://", "https://")):
        raise ValueError("A public source URL is required. Do not add guessed addresses.")
    with connect() as db:
        company_id = upsert_company(db, company, source_url=source_url)
        status = "PUBLICLY_LISTED_UNVERIFIED"
        try:
            cur = db.execute("""INSERT INTO contacts(company_id,company,name,email,normalized_email,title,phone,
                source_url,verification_status,discovered_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (company_id, company, name, email.strip(), normalize_email(email), title, phone, source_url, status, now_iso()))
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc).upper():
                raise ValueError("This email address is already in the contacts list.") from exc
            raise
        return int(cur.lastrowid)

def find_contacts() -> dict:
    """Search public sources for explicitly published addresses; no address guessing."""
    ensure_processing_allowed()
    from discovery.search_engine import SearchEngine
    from enrichment.recruiter_finder import find_recruiter_contacts
    engine = SearchEngine()
    with connect() as db:
        companies = db.execute("SELECT * FROM companies WHERE status!='SKIPPED' ORDER BY updated_at LIMIT ?",
                               (MAX_COMPANIES_PER_ENRICH_RUN,)).fetchall()
    added = 0
    company_results = []
    for company in companies:
        if not company["domain"]:
            company_results.append({"company": company["name"],
                                    "reason": "No employer domain is available to search publicly."})
            continue
        candidates = find_recruiter_contacts(company["name"], company["domain"], engine)
        added_for_company = 0
        for contact in candidates:
            try:
                add_contact(company["name"], contact["email"], contact.get("name", ""),
                            contact.get("title", ""), contact["source_url"])
                added += 1
                added_for_company += 1
            except ValueError:
                logger.info("Skipped a duplicate or invalid public contact for company id %s", company["id"])
        if added_for_company:
            reason = f"Added {added_for_company} publicly listed contact(s); review each cited source manually."
        elif candidates:
            reason = "Public evidence was found, but all matching contact records already exist or failed validation."
        else:
            reason = "No explicitly published, syntax-valid employer-domain email was found in the searched public results."
        company_results.append({"company": company["name"], "reason": reason})
    result = {"contacts_added": added, "companies_checked": len(companies),
              "companies_without_domain": sum(not c["domain"] for c in companies),
              "company_results": company_results}
    set_state("last_contact_discovery", json.dumps(result))
    return result

def run_matching() -> dict:
    ensure_processing_allowed()
    scan = scan_resumes()
    resumes = scan["resumes"]
    with connect() as db:
        rows = db.execute("SELECT * FROM jobs WHERE categories!='[]' AND status IN "
                          "('DISCOVERED','VERIFIED','MATCHED','CONTACT_FOUND') ORDER BY discovered_at DESC").fetchall()
        db.execute("DELETE FROM job_matches WHERE job_id IN "
                   "(SELECT id FROM jobs WHERE status IN ('SKIPPED','CLOSED','FAILED'))")
        projects = [dict(row) for row in db.execute("SELECT * FROM projects")]
    decoded_projects = []
    for p in projects:
        decoded_projects.append({**p, "technologies": json.loads(p["technologies"]),
                                 "skills": json.loads(p["skills"]), "categories": json.loads(p["categories"]),
                                 "verification_status": p["verification_status"]})
    count = 0
    for row in rows:
        job = dict(row)
        for key in ("categories", "required_skills", "preferred_skills"):
            job[key] = json.loads(job[key] or "[]")
        result = match_job(job, resumes=resumes, projects=decoded_projects)
        stamp = now_iso()
        with connect() as db:
            db.execute("""INSERT INTO job_matches(job_id,score,experience_match,matching_skills,missing_skills,missing_preferred_skills,
                projects,best_resume,location_compatibility,eligibility_concerns,reason,matched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET score=excluded.score,experience_match=excluded.experience_match,
            matching_skills=excluded.matching_skills,
            missing_skills=excluded.missing_skills,missing_preferred_skills=excluded.missing_preferred_skills,
            projects=excluded.projects,best_resume=excluded.best_resume,
                location_compatibility=excluded.location_compatibility,eligibility_concerns=excluded.eligibility_concerns,
                reason=excluded.reason,matched_at=excluded.matched_at""",
                 (row["id"], result.score, result.experience_match,
                  json.dumps(result.matching_skills), json.dumps(result.missing_skills),
                  json.dumps(result.missing_preferred_skills),
                 json.dumps(result.projects), result.best_resume, result.location_compatibility,
                 json.dumps(result.eligibility_concerns), result.reason, stamp))
            if row["status"] == "VERIFIED":
                db.execute("UPDATE jobs SET status='MATCHED' WHERE id=?", (row["id"],))
        count += 1
    return {"jobs_matched": count, "resumes_available": len(resumes),
            "missing_resume_categories": scan["report"]["coverage_gaps"]}

def generate_drafts(limit: int = 100) -> dict:
    ensure_processing_allowed()
    with connect() as db:
        candidates = db.execute("""SELECT id FROM jobs WHERE status IN ('DISCOVERED','VERIFIED','MATCHED','CONTACT_FOUND')
            ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    verified_ids = []
    ats_searcher = PublicATSSearch()
    scraper = CareerPageScraper()
    for candidate in candidates:
        if verify_job(candidate["id"], ats_searcher=ats_searcher, scraper=scraper):
            verified_ids.append(candidate["id"])
    if verified_ids:
        run_matching()
    if not verified_ids:
        return {"drafts_created": 0, "listings_rechecked": len(candidates),
                "listings_still_active": 0,
                "note": "No direct job page passed the current availability recheck."}
    placeholders = ",".join("?" for _ in verified_ids)
    with connect() as db:
        rows = db.execute(f"""SELECT j.*,m.score,m.best_resume,m.reason FROM jobs j
            JOIN job_matches m ON m.job_id=j.id WHERE j.id IN ({placeholders})
            AND j.status IN ('VERIFIED','MATCHED','CONTACT_FOUND') ORDER BY m.score DESC LIMIT ?""",
            (*verified_ids, limit)).fetchall()
    created = 0
    handled_companies: set[int] = set()
    for row in rows:
        company_id = int(row["company_id"]) if row["company_id"] is not None else 0
        if company_id in handled_companies:
            continue
        with connect() as db:
            contacts = db.execute("""SELECT * FROM contacts WHERE company_id=? AND status='ACTIVE'
                AND verification_status IN ('VERIFIED','PUBLICLY_LISTED_UNVERIFIED') ORDER BY
                CASE verification_status WHEN 'VERIFIED' THEN 0 ELSE 1 END, discovered_at LIMIT 1""",
                (row["company_id"],)).fetchone()
        if not contacts:
            continue
        job = dict(row)
        for key in ("categories", "required_skills", "preferred_skills"):
            job[key] = json.loads(job[key] or "[]")
        review_required = "Resume review required" in (row["reason"] or "")
        selected_resume = "" if review_required else (row["best_resume"] or "")
        job["resume_path"] = selected_resume
        draft = generate_email(job, dict(contacts), active_listing=True)
        draft["resume_path"] = selected_resume
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            duplicate = db.execute("SELECT 1 FROM email_drafts WHERE company_id=? "
                                   "AND status NOT IN ('REJECTED','FAILED') LIMIT 1", (company_id,)).fetchone()
            if not duplicate:
                db.execute("""INSERT INTO email_drafts(job_id,company_id,contact_id,recipient,subject,body,resume_path,
                    source_links,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (row["id"], row["company_id"], contacts["id"], draft["recipient"], draft["subject"], draft["body"],
                     draft["resume_path"], json.dumps(draft["source_links"]), "AWAITING_APPROVAL", now_iso(), now_iso()))
                db.execute("UPDATE jobs SET status='DRAFTED' WHERE id=?", (row["id"],))
                created += 1
        handled_companies.add(company_id)
    return {"drafts_created": created, "listings_rechecked": len(candidates),
            "listings_still_active": len(verified_ids),
            "note": "Only direct job pages rechecked as available can enter draft preparation."}

def generate_proactive_drafts(limit: int = 20) -> dict:
    """Prepare inquiry drafts only for verified technology companies with no verified open job."""
    ensure_processing_allowed()
    from matching.resume_matcher import select_resume
    with connect() as db:
        companies = db.execute("""SELECT c.* FROM companies c WHERE c.status='VERIFIED'
            AND c.technology_related=1 AND c.description!='' AND c.website!='' AND c.careers_url!=''
            AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.company_id=c.id
                AND j.status IN ('VERIFIED','MATCHED','CONTACT_FOUND'))
            AND NOT EXISTS (SELECT 1 FROM email_drafts d WHERE d.company_id=c.id
                AND d.status NOT IN ('REJECTED','FAILED'))
            ORDER BY c.updated_at DESC LIMIT ?""", (limit,)).fetchall()
    created = 0
    for company in companies:
        with connect() as db:
            contact = db.execute("""SELECT * FROM contacts WHERE company_id=? AND status='ACTIVE'
                AND verification_status IN ('VERIFIED','PUBLICLY_LISTED_UNVERIFIED')
                ORDER BY CASE verification_status WHEN 'VERIFIED' THEN 0 ELSE 1 END,discovered_at LIMIT 1""",
                (company["id"],)).fetchone()
            resume_rows = [dict(r) for r in db.execute("SELECT * FROM resumes WHERE available=1")]
        if not contact:
            continue
        resumes = [{"path": r["path"], "category": r["category"],
                    "skills": json.loads(r["skills"] or "[]")} for r in resume_rows]
        resume = select_resume(["software", "ai_ml"], ["Python", "REST APIs"], resumes)
        resume_path = (resume.get("path", "") if resume and not resume.get("review_required") else "")
        job = {"title": "Technology Internship Inquiry", "company": company["name"],
               "url": company["careers_url"], "source_url": company["website"],
               "categories": ["software", "ai_ml"], "required_skills": ["Python", "REST APIs"],
               "resume_path": resume_path}
        draft = generate_email(job, dict(contact), dict(company), active_listing=False)
        draft["resume_path"] = resume_path
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            duplicate = db.execute("SELECT 1 FROM email_drafts WHERE company_id=? "
                                   "AND status NOT IN ('REJECTED','FAILED') LIMIT 1", (company["id"],)).fetchone()
            if not duplicate:
                db.execute("""INSERT INTO email_drafts(company_id,contact_id,recipient,subject,body,resume_path,
                    source_links,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (company["id"], contact["id"], draft["recipient"], draft["subject"], draft["body"],
                     draft["resume_path"], json.dumps(draft["source_links"]), "AWAITING_APPROVAL", now_iso(), now_iso()))
                created += 1
    return {"proactive_drafts_created": created}

def export_jobs(fmt: str = "csv") -> Path:
    if fmt not in {"csv", "json"}:
        raise ValueError("Export format must be csv or json.")
    ensure_directories()
    with connect() as db:
        rows = [dict(r) for r in db.execute("""SELECT j.*,m.score,m.matching_skills,m.missing_skills,
            m.projects,m.best_resume,m.reason FROM jobs j LEFT JOIN job_matches m ON m.job_id=j.id ORDER BY j.id DESC""")]
    path = EXPORTS_DIR / ("jobs.csv" if fmt == "csv" else "jobs.json")
    if fmt == "json":
        path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    elif rows:
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)
    else:
        path.write_text("id,title,company,url,status,score\n", encoding="utf-8-sig")
    return path

def run_pipeline(role: str | None = None, location: str | None = None,
                 all_roles: bool = True, max_queries: int = MAX_SEARCH_QUERIES) -> dict:
    ensure_directories()
    started = now_iso()
    set_state("pipeline_status", "RUNNING")
    set_state("pipeline_started_at", started)
    set_state("pipeline_last_error", "")
    try:
        result = {"discovery": discover_jobs(role, location, all_roles, max_queries),
                  "company_discovery": discover_companies(),
                  "enrichment": enrich_companies(), "matching": run_matching(),
                  "contacts": find_contacts(), "drafts": generate_drafts(),
                  "proactive_drafts": generate_proactive_drafts()}
        morning_report()
    except Exception as exc:
        set_state("pipeline_status", "FAILED")
        set_state("pipeline_finished_at", now_iso())
        set_state("pipeline_last_error", f"{type(exc).__name__}: {str(exc)[:400]}")
        logger.exception("Pipeline run failed")
        raise
    set_state("pipeline_status", "SUCCEEDED")
    set_state("pipeline_finished_at", now_iso())
    return result

def discover_companies(limit: int = 12) -> dict:
    ensure_processing_allowed()
    from discovery.company_discovery import CompanyDiscovery
    leads = CompanyDiscovery().discover(limit=limit)
    added = 0
    for lead in leads:
        with connect() as db:
            company_id = upsert_company(db, lead["name"], lead["domain"], lead["website"], lead["source_url"])
            db.execute("UPDATE companies SET status='DISCOVERED' WHERE id=?", (company_id,))
        added += 1
    return {"company_leads_found": len(leads), "companies_added_or_updated": added}
