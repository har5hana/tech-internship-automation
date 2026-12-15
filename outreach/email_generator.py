from __future__ import annotations
from config import load_profile
from .email_templates import ACTIVE_LISTING, PROACTIVE_INQUIRY
from .personalization import audience_sentence, choose_projects, recipient_greeting
from .subject_generator import make_subject

def _verified_link(profile: dict, name: str) -> str:
    item = profile.get(name) or {}
    return item.get("url", "") if item.get("verified") else ""

def _signature(profile: dict) -> str:
    lines = [profile.get("full_name", ""), profile.get("signature_title", "Technology Internship Applicant"),
             profile.get("location", "")]
    if profile.get("phone"):
        lines.append(profile["phone"])
    if profile.get("email"):
        lines.append(profile["email"])
    for key, label in (("github", "GitHub"), ("portfolio", "Portfolio"), ("linkedin", "LinkedIn")):
        url = _verified_link(profile, key)
        if url:
            lines.append(f"{label}: {url}")
    return "\n".join(line for line in lines if line)

def _project_sentence(projects: list[dict]) -> str:
    if not projects:
        return "I would be glad to share relevant project examples if useful."
    items = []
    for project in projects[:2]:
        words = project.get("description", "").rstrip(".").split()
        description = " ".join(words[:18]) + ("..." if len(words) > 18 else "")
        link = project.get("repository_url", "")
        detail = f" ({description})" if description else ""
        if link:
            detail += f" — {link}"
        items.append(f"{project['name']}{detail}")
    return "Relevant documented projects: " + "; ".join(items) + "."

def generate_email(job: dict, contact: dict | None = None, company: dict | None = None,
                   profile: dict | None = None, projects: list[dict] | None = None,
                   active_listing: bool = True) -> dict:
    """Build an editable, fact-grounded draft; this function never sends mail."""
    profile = profile or load_profile()
    title = job.get("title") or "technology internship"
    company_name = job.get("company") or "the company"
    categories = job.get("categories") or []
    skills = job.get("required_skills") or []
    resume_sentence = ("I have attached the most relevant resume for your review."
                       if job.get("resume_path") else "I can share a suitable resume on request.")
    relevant = projects if projects is not None else choose_projects(categories, skills, 2)
    focus = ", ".join(skills[:3]) if skills else title.lower()
    if active_listing:
        body = ACTIVE_LISTING.format(
            greeting=recipient_greeting(contact), audience_sentence=audience_sentence(contact),
            title=title, company=company_name, focus=focus,
            project_sentence=_project_sentence(relevant), resume_sentence=resume_sentence,
            signature=_signature(profile))
    else:
        context = (company or {}).get("description") or (company or {}).get("sector") or "its technology work"
        body = PROACTIVE_INQUIRY.format(
            greeting=recipient_greeting(contact), audience_sentence=audience_sentence(contact),
            company=company_name, focus=focus,
            company_context=context, project_sentence=_project_sentence(relevant),
            resume_sentence=resume_sentence, signature=_signature(profile))
    recipient = (contact or {}).get("email", "")
    subject_title = title if active_listing else "Technology Internship Inquiry"
    return {"recipient": recipient,
            "subject": make_subject(subject_title, profile.get("full_name", ""), company_name),
            "body": body, "resume_path": "", "project_names": [p.get("name") for p in relevant],
            "source_links": [link for link in [job.get("url"), job.get("application_url"), job.get("source_url"),
               _verified_link(profile, "github"), _verified_link(profile, "portfolio"),
               _verified_link(profile, "linkedin"),
               *[p.get("repository_url", "") for p in relevant]] if link],
            "word_count": len(body.split()), "status": "AWAITING_APPROVAL"}
