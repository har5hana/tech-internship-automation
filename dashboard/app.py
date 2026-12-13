from __future__ import annotations
import json
import sys
from pathlib import Path
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from database import connect, initialize
from mailer.approval_manager import approve_draft, reject_draft, mark_contact_verified, save_draft_edits
from mailer.smtp_client import send_approved
from tracking.analytics import overview
from tracking.application_tracker import update_application

st.set_page_config(page_title="Internship Workspace", page_icon="🧭", layout="wide")
initialize()
st.title("Technology Internship Workspace")
st.caption("Local SQLite dashboard · Search leads are not verified openings · Every email requires review.")
metrics = overview()
cols = st.columns(5)
for col, key, label in zip(cols, ["total_jobs", "matched_jobs", "contacts", "pending_drafts", "sent"],
                           ["Jobs", "Matched", "Contacts", "Drafts to review", "Emails sent"]):
    col.metric(label, metrics[key])
tab_jobs, tab_contacts, tab_drafts, tab_analytics = st.tabs(["Jobs", "Contacts", "Email drafts", "Analytics"])
with tab_jobs:
    with connect() as db:
        rows = db.execute("""SELECT j.*,m.score,m.matching_skills,m.missing_skills,m.missing_preferred_skills,m.projects,m.best_resume,
            m.reason,a.status AS application_status FROM jobs j LEFT JOIN job_matches m ON m.job_id=j.id
            LEFT JOIN applications a ON a.job_id=j.id ORDER BY COALESCE(m.score,0) DESC""").fetchall()
    data = [dict(r) for r in rows]
    roles = sorted({c for r in data for c in json.loads(r["categories"] or "[]")})
    locations = sorted({r["location"] or "Unknown" for r in data})
    q = st.text_input("Search title or company")
    role = st.selectbox("Role category", ["All", *roles])
    loc = st.selectbox("Location", ["All", *locations])
    floor = st.slider("Minimum match score", 0, 100, 0)
    for job in data:
        if q and q.casefold() not in (job["title"] + job["company"]).casefold(): continue
        if role != "All" and role not in json.loads(job["categories"] or "[]"): continue
        if loc != "All" and (job["location"] or "Unknown") != loc: continue
        if (job["score"] or 0) < floor: continue
        with st.expander(f"{job['score'] or 0}/100 · {job['title']} — {job['company']} · {job['status']}"):
            st.write(job.get("description", "")[:4000])
            st.write("Matching skills:", ", ".join(json.loads(job["matching_skills"] or "[]")))
            st.write("Missing skills:", ", ".join(json.loads(job["missing_skills"] or "[]")))
            st.write("Missing preferred skills:", ", ".join(json.loads(job["missing_preferred_skills"] or "[]")))
            st.write("Projects:", ", ".join(json.loads(job["projects"] or "[]")))
            st.write("Resume:", job.get("best_resume") or "No resume available; review required")
            st.caption(job.get("reason", ""))
            st.link_button("Open original listing", job["url"])
            status_options = ["DISCOVERED", "VERIFIED", "MATCHED", "CONTACT_FOUND", "DRAFTED",
                              "AWAITING_APPROVAL", "APPROVED", "SENT", "APPLIED", "INTERVIEW",
                              "REJECTED", "CLOSED", "SKIPPED", "FAILED", "UNSUBSCRIBED"]
            current_status = job.get("application_status") or job["status"]
            index = status_options.index(current_status) if current_status in status_options else 0
            status_value = st.selectbox("Application status", status_options, index=index, key=f"status-{job['id']}")
            notes = st.text_input("Application note", key=f"note-{job['id']}")
            if st.button("Save application status", key=f"track-{job['id']}"):
                update_application(job["id"], status_value, notes)
                st.success("Application status updated.")
with tab_contacts:
    with connect() as db:
        contacts = db.execute("SELECT * FROM contacts ORDER BY company,name").fetchall()
    for contact in contacts:
        item = dict(contact)
        st.write(f"{item['company']} · {item['name'] or 'Name not listed'} · {item['title'] or 'Role unknown'} · "
                 f"{item['email']} · {item['verification_status']}")
        if item["source_url"]:
            st.link_button(f"Check public source for contact {item['id']}", item["source_url"])
        if item["verification_status"] != "VERIFIED":
            with st.form(f"verify-{item['id']}"):
                source = st.text_input("Public source URL confirmed by you", key=f"source-{item['id']}")
                if st.form_submit_button("Mark manually verified"):
                    mark_contact_verified(item["id"], source)
                    st.rerun()
with tab_drafts:
    with connect() as db:
        drafts = db.execute("""SELECT d.*,j.title AS job_title,j.company AS company_name
            FROM email_drafts d LEFT JOIN jobs j ON j.id=d.job_id ORDER BY d.created_at DESC""").fetchall()
    for draft in drafts:
        item = dict(draft)
        with st.expander(f"#{item['id']} · {item['status']} · {item['job_title'] or 'Inquiry'} · {item['recipient']}"):
            st.text_input("Recipient", item["recipient"], key=f"to-{item['id']}", disabled=True)
            subject = st.text_input("Subject", item["subject"], key=f"subject-{item['id']}")
            body = st.text_area("Email body", item["body"], height=320, key=f"body-{item['id']}")
            if st.button("Save edits", key=f"save-{item['id']}"):
                try:
                    save_draft_edits(item["id"], subject, body)
                    st.success("Draft saved. Any earlier approval has been cleared; approve the final text again.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            if item["status"] == "AWAITING_APPROVAL":
                if st.button("Approve this draft", key=f"approve-{item['id']}"):
                    approve_draft(item["id"]); st.rerun()
                if st.button("Reject this draft", key=f"reject-{item['id']}"):
                    reject_draft(item["id"], "Rejected in dashboard"); st.rerun()
            elif item["status"] == "APPROVED":
                if st.button("Send approved email", key=f"send-{item['id']}"):
                    try:
                        send_approved(item["id"])
                        st.success("Email sent.")
                    except Exception as exc:
                        st.error(str(exc))
            st.write("Resume:", item["resume_path"] or "None")
            if "review required" in item["body"].casefold():
                st.warning("Review the resume choice or add a suitable PDF before sending.")
            st.write("Sources:", item["source_links"])
with tab_analytics:
    st.json(metrics)
    with connect() as db:
        all_jobs = [dict(r) for r in db.execute("SELECT categories,company,location,discovered_at FROM jobs")]
        by_company = db.execute("SELECT company,count(*) AS n FROM jobs GROUP BY company ORDER BY n DESC LIMIT 20").fetchall()
        status = db.execute("SELECT status,count(*) AS n FROM applications GROUP BY status").fetchall()
        by_location = db.execute("SELECT location AS label,count(*) AS count FROM jobs GROUP BY location ORDER BY count DESC").fetchall()
        weekly = db.execute("SELECT strftime('%Y-%W',discovered_at) AS label,count(*) AS count "
                            "FROM jobs GROUP BY label ORDER BY label").fetchall()
    from collections import Counter
    role_counts = Counter(category for job in all_jobs for category in json.loads(job["categories"] or "[]"))
    charts = [
        ("Jobs by role", [{"label": k, "count": v} for k, v in role_counts.items()], "bar"),
        ("Jobs by company", [dict(r, label=r["company"], count=r["n"]) for r in by_company], "bar"),
        ("Jobs by location", [dict(r) for r in by_location], "bar"),
        ("Application status", [{"label": r["status"], "count": r["n"]} for r in status], "bar"),
        ("Weekly job discovery trend", [dict(r) for r in weekly], "line"),
    ]
    for label, data, kind in charts:
        st.subheader(label)
        if data:
            if kind == "line":
                st.line_chart(data, x="label", y="count")
            else:
                st.bar_chart(data, x="label", y="count")
        else:
            st.info("No data to chart yet.")
