from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

st.set_page_config(page_title="Internship Workspace", page_icon="🧭", layout="wide")

from config import GLOBAL_PAUSE_FILE, RESUMES_DIR, SEARCH_BACKENDS, load_taxonomy
from database import connect, get_state, initialize, set_state

try:
    initialize()
except (OSError, sqlite3.Error) as exc:
    st.error(f"The local database could not be opened: {exc}. Check TIA_DATABASE, file permissions, and available disk space, then reload the dashboard.")
    st.stop()

from mailer.approval_manager import (approve_draft, mark_contact_verified, reject_draft,
                                     save_draft_edits)
from mailer.smtp_client import MailSendError, send_approved
from tracking.analytics import overview
from tracking.application_tracker import update_application


def _list(value: str | None) -> list:
    try:
        result = json.loads(value or "[]")
        return result if isinstance(result, list) else []
    except (TypeError, ValueError):
        return []


def _run_action(label: str, action) -> None:
    try:
        with st.spinner(label):
            result = action()
        st.success(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        st.error(f"{exc} Check the error details, local configuration, and pause state, then retry.")


st.title("Technology Internship Workspace")
st.caption("Local SQLite dashboard · Search results are leads until a direct listing is rechecked · Drafts require individual review and approval.")

paused = GLOBAL_PAUSE_FILE.exists() or get_state("paused", "0") == "1"
pause_col, status_col = st.columns([1, 4])
with pause_col:
    if paused:
        st.warning("Processing and sending are paused.")
        if st.button("Resume processing"):
            GLOBAL_PAUSE_FILE.unlink(missing_ok=True)
            set_state("paused", "0")
            st.rerun()
    elif st.button("Pause processing and sending"):
        GLOBAL_PAUSE_FILE.write_text("Paused from dashboard.\n", encoding="utf-8")
        set_state("paused", "1")
        st.rerun()
with status_col:
    try:
        metrics = overview()
        cols = st.columns(5)
        for col, key, label in zip(cols, ["total_jobs", "matched_jobs", "contacts", "pending_drafts", "sent"],
                                   ["Jobs", "Matched", "Contacts", "Drafts to review", "Emails sent"]):
            col.metric(label, metrics[key])
    except sqlite3.Error as exc:
        st.error(f"Could not read workspace metrics: {exc}. Check the database file and reload.")
        st.stop()

tab_jobs, tab_resumes, tab_contacts, tab_drafts, tab_pipeline, tab_analytics = st.tabs(
    ["Jobs", "Resumes", "Contacts", "Email drafts", "Pipeline & provider health", "Analytics"])

with tab_jobs:
    st.subheader("Discover and review opportunities")
    with st.form("job-discovery"):
        taxonomy = load_taxonomy().get("categories", {})
        role_keys = list(taxonomy)
        role_choice = st.selectbox("Role", ["All roles", *role_keys],
                                   format_func=lambda key: "All roles" if key == "All roles" else taxonomy[key].get("label", key))
        search_location = st.text_input("Search location", value="India")
        query_limit = st.number_input("Maximum search queries", min_value=1, max_value=100, value=12)
        discover_submitted = st.form_submit_button("Search public providers")
    if discover_submitted:
        from pipeline import discover_jobs
        role = None if role_choice == "All roles" else role_choice
        _run_action("Searching public job providers…",
                    lambda: discover_jobs(role=role, location=search_location.strip() or None,
                                          all_roles=role is None, max_queries=int(query_limit)))

    left, right = st.columns(2)
    with left:
        if st.button("Recalculate match scores", key="jobs-match"):
            from pipeline import run_matching
            _run_action("Scanning local resumes and matching jobs…", run_matching)
    with right:
        st.caption("A score is an explainable ranking aid. Confirm the source and requirements yourself.")

    try:
        with connect() as db:
            rows = db.execute("""SELECT j.*,m.score,m.experience_match,m.matching_skills,m.missing_skills,
                m.missing_preferred_skills,m.projects,m.best_resume,m.reason,a.status AS application_status
                FROM jobs j LEFT JOIN job_matches m ON m.job_id=j.id
                LEFT JOIN applications a ON a.job_id=j.id ORDER BY COALESCE(m.score,0) DESC,j.discovered_at DESC""").fetchall()
    except sqlite3.Error as exc:
        st.error(f"Could not load saved opportunities: {exc}. Check the database file and reload.")
        rows = []
    data = [dict(row) for row in rows]
    if not data:
        st.info("No saved job leads yet. Choose a role and search public providers above.")
    else:
        roles = sorted({category for item in data for category in _list(item["categories"])})
        locations = sorted({item["location"] or "Unknown" for item in data})
        companies = sorted({item["company"] for item in data if item["company"] and item["company"] != "Unknown company"})
        f1, f2, f3 = st.columns(3)
        with f1:
            q = st.text_input("Filter title or company")
            role_filter = st.selectbox("Filter role category", ["All", *roles])
        with f2:
            location_filter = st.selectbox("Filter location", ["All", *locations])
            company_filter = st.selectbox("Filter company", ["All", *companies])
        with f3:
            remote_filter = st.selectbox("Work mode", ["All", "Remote", "On-site", "Unclear"])
            score_floor = st.slider("Minimum relevance score", 0, 100, 0)
        filtered = []
        for job in data:
            categories = _list(job["categories"])
            text = f"{job['title']} {job['company']}".casefold()
            mode = (job.get("work_mode") or "").casefold()
            remote_hint = f"{mode} {job.get('location') or ''}".casefold()
            if q and q.casefold() not in text:
                continue
            if role_filter != "All" and role_filter not in categories:
                continue
            if location_filter != "All" and (job["location"] or "Unknown") != location_filter:
                continue
            if company_filter != "All" and job["company"] != company_filter:
                continue
            if remote_filter == "Remote" and "remote" not in remote_hint:
                continue
            if remote_filter == "On-site" and not any(tag in remote_hint for tag in ("on-site", "onsite", "on site")):
                continue
            if remote_filter == "Unclear" and any(tag in remote_hint for tag in ("remote", "on-site", "onsite", "on site")):
                continue
            if (job["score"] or 0) < score_floor:
                continue
            filtered.append(job)
        st.caption(f"Showing {len(filtered)} of {len(data)} saved opportunities.")
        if not filtered:
            st.info("No saved opportunities match these filters. Widen a filter or run a new search.")
        for job in filtered:
            score = job["score"] or 0
            with st.expander(f"{score:g}/100 · {job['title']} — {job['company']} · {job['status']}"):
                st.write(job.get("description") or "The source did not provide a description.")
                st.write("Location:", job.get("location") or "Not stated",
                         "· Work mode:", job.get("work_mode") or "Not stated",
                         "· Employment:", job.get("employment_type") or "Not stated")
                st.write("Matching documented skills:", ", ".join(_list(job.get("matching_skills"))))
                st.write("Missing stated skills:", ", ".join(_list(job.get("missing_skills"))))
                st.write("Missing preferred skills:", ", ".join(_list(job.get("missing_preferred_skills"))))
                st.write("Relevant verified projects:", ", ".join(_list(job.get("projects"))))
                st.write("Experience evidence match:", f"{job.get('experience_match', 50):g}/100")
                st.write("Selected resume:", job.get("best_resume") or "No suitable parsed resume; review the resume tab.")
                st.caption(job.get("reason") or "No match explanation has been calculated yet.")
                link_cols = st.columns(2)
                with link_cols[0]:
                    if job.get("url", "").startswith(("https://", "http://")):
                        st.link_button("Open source listing", job["url"])
                with link_cols[1]:
                    application_url = job.get("application_url") or ""
                    if application_url.startswith(("https://", "http://")):
                        st.link_button("Open application page", application_url)
                    else:
                        st.caption("No separate application URL was published; use the source listing.")
                if job.get("source_url"):
                    st.caption(f"Discovery evidence: {job['source_url']}")
                if job["status"] in {"DISCOVERED", "VERIFIED", "MATCHED", "CONTACT_FOUND"}:
                    if st.button("Recheck this listing", key=f"verify-{job['id']}"):
                        from pipeline import verify_job
                        _run_action("Checking the live source listing…", lambda: {
                            "active": verify_job(job["id"]), "job_id": job["id"]})
                        st.rerun()
                status_options = ["DISCOVERED", "VERIFIED", "MATCHED", "CONTACT_FOUND", "DRAFTED",
                                  "AWAITING_APPROVAL", "APPROVED", "SENT", "APPLIED", "INTERVIEW",
                                  "REJECTED", "CLOSED", "SKIPPED", "FAILED", "UNSUBSCRIBED"]
                current_status = job.get("application_status") or job["status"]
                index = status_options.index(current_status) if current_status in status_options else 0
                status_value = st.selectbox("Application tracking status", status_options, index=index,
                                            key=f"status-{job['id']}")
                notes = st.text_input("Application note", key=f"note-{job['id']}")
                if st.button("Save tracking status", key=f"track-{job['id']}"):
                    try:
                        update_application(job["id"], status_value, notes)
                        st.success("Application status updated.")
                    except (ValueError, sqlite3.Error) as exc:
                        st.error(f"Could not save application status: {exc}")

with tab_resumes:
    st.subheader("Resume upload and coverage")
    taxonomy = load_taxonomy().get("categories", {})
    upload_category = st.selectbox("Resume role category", list(taxonomy),
                                   format_func=lambda key: taxonomy[key].get("label", key))
    uploaded = st.file_uploader("Upload a text-readable PDF (maximum 10 MB)", type=["pdf"])
    if st.button("Save resume locally", disabled=uploaded is None):
        from matching.resume_parser import save_uploaded_resume
        from pipeline import scan_resumes
        try:
            saved_path = save_uploaded_resume(uploaded.name, uploaded.getvalue(), upload_category)
            result = scan_resumes()
            st.success(f"Saved locally as {saved_path.name}; found {len(result['resumes'])} available PDF resume(s).")
        except (ValueError, OSError, sqlite3.Error) as exc:
            st.error(f"Resume upload failed: {exc}. Choose a valid PDF, check available disk space, and retry.")
    if st.button("Rescan local resumes"):
        from pipeline import scan_resumes
        try:
            result = scan_resumes()
            st.success(f"Scanned {len(result['resumes'])} PDF resume(s).")
        except (OSError, sqlite3.Error) as exc:
            st.error(f"Resume scan failed: {exc}. Check the resumes folder and database permissions.")
    try:
        with connect() as db:
            resumes = [dict(row) for row in db.execute(
                "SELECT filename,category,available,skills,scanned_at FROM resumes ORDER BY category,filename")]
        if resumes:
            st.dataframe([{"File": row["filename"], "Role category": row["category"],
                           "Available": bool(row["available"]), "Extracted skills": ", ".join(_list(row["skills"])),
                           "Last scanned": row["scanned_at"]} for row in resumes], use_container_width=True)
            missing = sorted(set(taxonomy) - {row["category"] for row in resumes if row["available"]})
            if missing:
                st.info("Resume coverage gaps: " + ", ".join(missing))
        else:
            st.info("No resume scan has been saved. Upload a PDF or rescan the local resumes folder.")
    except sqlite3.Error as exc:
        st.error(f"Could not read resume coverage: {exc}")

with tab_contacts:
    st.subheader("Public contact evidence")
    if st.button("Search public hiring-team sources"):
        from pipeline import find_contacts
        _run_action("Searching public result snippets for published employer contacts…", find_contacts)
    try:
        with connect() as db:
            contacts = [dict(row) for row in db.execute("SELECT * FROM contacts ORDER BY company,name")]
            contact_summary = json.loads(get_state("last_contact_discovery", "{}"))
        if contacts:
            for item in contacts:
                st.write(f"{item['company']} · {item['name'] or 'Name not listed'} · "
                         f"{item['title'] or 'Role not stated'} · {item['email']} · {item['verification_status']}")
                if item["source_url"] and item["source_url"].startswith(("https://", "http://")):
                    st.link_button(f"Open contact evidence #{item['id']}", item["source_url"])
                if item["verification_status"] != "VERIFIED":
                    with st.form(f"verify-contact-{item['id']}"):
                        source = st.text_input("Public page where you manually confirmed this address",
                                               value=item["source_url"] or "")
                        if st.form_submit_button("Mark manually verified"):
                            try:
                                mark_contact_verified(item["id"], source)
                                st.rerun()
                            except (ValueError, sqlite3.Error) as exc:
                                st.error(f"Contact verification failed: {exc}")
        else:
            st.info("No contacts have been found. Run a public contact search or add a contact with a source you personally reviewed.")
        for result in contact_summary.get("company_results", []):
            st.caption(f"{result.get('company', 'Company')}: {result.get('reason', 'No contact result recorded.')}")
    except (sqlite3.Error, ValueError) as exc:
        st.error(f"Could not load contact provenance: {exc}")

with tab_drafts:
    st.subheader("Review, edit, and individually approve drafts")
    try:
        with connect() as db:
            drafts = [dict(row) for row in db.execute("""SELECT d.*,j.title AS job_title,j.company AS company_name
                FROM email_drafts d LEFT JOIN jobs j ON j.id=d.job_id ORDER BY d.created_at DESC""")]
    except sqlite3.Error as exc:
        st.error(f"Could not load email drafts: {exc}")
        drafts = []
    if not drafts:
        st.info("No drafts exist. Generate drafts from the pipeline after reviewing active listings and contact evidence.")
    for item in drafts:
        with st.expander(f"#{item['id']} · {item['status']} · {item['job_title'] or 'Inquiry'} · {item['recipient']}"):
            st.text_input("Recipient", item["recipient"], key=f"to-{item['id']}", disabled=True)
            subject = st.text_input("Subject", item["subject"], key=f"subject-{item['id']}")
            body = st.text_area("Email body", item["body"], height=300, key=f"body-{item['id']}")
            if st.button("Save edits", key=f"save-{item['id']}"):
                try:
                    save_draft_edits(item["id"], subject, body)
                    st.success("Draft saved. Any earlier approval was cleared; approve the final text again.")
                    st.rerun()
                except (ValueError, sqlite3.Error) as exc:
                    st.error(f"Could not save draft: {exc}")
            if item["status"] == "AWAITING_APPROVAL":
                if st.button("Approve this individual draft", key=f"approve-{item['id']}"):
                    try:
                        approve_draft(item["id"])
                        st.rerun()
                    except (ValueError, sqlite3.Error) as exc:
                        st.error(f"Approval failed: {exc}")
                if st.button("Reject this draft", key=f"reject-{item['id']}"):
                    try:
                        reject_draft(item["id"], "Rejected in dashboard")
                        st.rerun()
                    except (ValueError, sqlite3.Error) as exc:
                        st.error(f"Rejection failed: {exc}")
            elif item["status"] == "APPROVED":
                st.warning("This exact draft is approved. Sending still checks the global pause, public contact verification, suppression list, schedule, daily cap, and duplicate-send rules.")
                if st.button("Send this approved email now", key=f"send-{item['id']}"):
                    try:
                        send_approved(item["id"])
                        st.success("Email sent and recorded.")
                    except (MailSendError, RuntimeError, OSError, sqlite3.Error) as exc:
                        st.error(f"Email was not sent: {exc}")
            st.write("Resume attachment:", item["resume_path"] or "None")
            if "review required" in item["body"].casefold():
                st.warning("Review the resume choice or add a suitable PDF before sending.")
            source_links = _list(item.get("source_links"))
            if source_links:
                st.write("Source evidence:")
                for index, link in enumerate(source_links, 1):
                    if str(link).startswith(("https://", "http://")):
                        st.link_button(f"Open draft source {index}", link)

with tab_pipeline:
    st.subheader("Run preparation steps")
    p1, p2 = st.columns(2)
    with p1:
        if st.button("Run complete preparation pipeline", disabled=paused):
            from pipeline import run_pipeline
            _run_action("Running discovery, enrichment, matching, contact search, and draft preparation…", run_pipeline)
    with p2:
        if st.button("Generate drafts for rechecked listings", disabled=paused):
            from pipeline import generate_drafts
            _run_action("Rechecking job pages and preparing review drafts…", generate_drafts)
    try:
        with connect() as db:
            history = [dict(row) for row in db.execute(
                "SELECT query,source,result_count,status,detail,searched_at FROM search_history ORDER BY id DESC LIMIT 30")]
        status = get_state("pipeline_status", "NOT RUN")
        started = get_state("pipeline_started_at", "")
        finished = get_state("pipeline_finished_at", "")
        last_error = get_state("pipeline_last_error", "")
        st.write(f"Last pipeline status: **{status}** · started {started or 'never'} · finished {finished or 'not finished'}")
        if status == "RUNNING" and started:
            try:
                age_minutes = (datetime.now().astimezone() - datetime.fromisoformat(started).astimezone()).total_seconds() / 60
                if age_minutes > 60:
                    st.warning("The last pipeline still says RUNNING and is over an hour old; it may have been interrupted. Start a fresh run after checking the error log.")
            except ValueError:
                pass
        if last_error:
            st.error("Last pipeline error: " + last_error)
        health_col, history_col = st.columns(2)
        with health_col:
            st.markdown("**Search provider health (last observed)**")
            from discovery.search_engine import SearchEngine
            provider_health = SearchEngine.provider_health_snapshot()
            for backend in [item.strip() for item in SEARCH_BACKENDS.split(",") if item.strip()]:
                detail = provider_health.get(backend)
                if detail:
                    st.write(f"{backend}: {detail.get('status', 'unknown')} · {detail.get('detail', '')} · {detail.get('checked_at', '')}")
                else:
                    st.write(f"{backend}: not checked yet")
            st.caption("Provider status is based on actual searches; opening this page does not send health-check queries.")
        with history_col:
            st.markdown("**Recent search history**")
            if history:
                st.dataframe(history, use_container_width=True, hide_index=True)
            else:
                st.info("Search history is empty. Run a search to record provider results.")
    except (sqlite3.Error, ValueError) as exc:
        st.error(f"Could not load pipeline status or provider diagnostics: {exc}")

with tab_analytics:
    st.subheader("Workspace analytics")
    st.json(metrics)
    try:
        with connect() as db:
            all_jobs = [dict(row) for row in db.execute("SELECT categories,company,location,discovered_at FROM jobs")]
            by_company = [dict(row) for row in db.execute("SELECT company,count(*) AS count FROM jobs GROUP BY company ORDER BY count DESC LIMIT 20")]
            status_rows = [dict(row) for row in db.execute("SELECT status,count(*) AS count FROM applications GROUP BY status")]
            by_location = [dict(row) for row in db.execute("SELECT location AS label,count(*) AS count FROM jobs GROUP BY location ORDER BY count DESC")]
            weekly = [dict(row) for row in db.execute("SELECT strftime('%Y-%W',discovered_at) AS label,count(*) AS count FROM jobs GROUP BY label ORDER BY label")]
        from collections import Counter
        role_counts = Counter(category for job in all_jobs for category in _list(job["categories"]))
        charts = [
            ("Jobs by role", [{"label": key, "count": value} for key, value in role_counts.items()], "bar"),
            ("Jobs by company", [dict(row, label=row["company"]) for row in by_company], "bar"),
            ("Jobs by location", by_location, "bar"),
            ("Application status", [{"label": row["status"], "count": row["count"]} for row in status_rows], "bar"),
            ("Weekly job discovery trend", weekly, "line"),
        ]
        for label, chart_data, kind in charts:
            st.subheader(label)
            if chart_data:
                if kind == "line":
                    st.line_chart(chart_data, x="label", y="count")
                else:
                    st.bar_chart(chart_data, x="label", y="count")
            else:
                st.info("No data to chart yet.")
    except sqlite3.Error as exc:
        st.error(f"Could not load analytics: {exc}")
