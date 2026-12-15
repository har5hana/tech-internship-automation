from __future__ import annotations
from config import MAX_RESULTS_PER_QUERY
from discovery.job_extractor import _safe_http_link
from .email_validator import extract_public_emails
from .company_inference import public_suffix_domain

CONTACT_TITLES = ["technical recruiter", "talent acquisition", "university recruiter",
                  "campus recruitment", "engineering recruiter", "data science recruiter",
                  "AI recruiter", "engineering manager", "data engineering manager"]

def public_contact_candidates(company: str, domain: str, engine):
    """Return only addresses explicitly present in public search result text."""
    found = {}
    for title in CONTACT_TITLES[:5]:
        query = f'"{company}" "{title}" recruiter contact email'
        resolve_url = getattr(engine, "resolve_result_url", None)
        for result in engine.search(query, MAX_RESULTS_PER_QUERY):
            source = result.get("href") or result.get("url") or ""
            if resolve_url:
                source = resolve_url(source, query)
            source = _safe_http_link(source)
            if not source.startswith(("https://", "http://")):
                continue
            text = f"{result.get('title', '')} {result.get('body', '')}"
            for address in extract_public_emails(text):
                if domain and public_suffix_domain(address.rsplit("@", 1)[1]) != public_suffix_domain(domain):
                    continue
                found.setdefault(address.casefold(), {
                    "email": address, "name": "", "title": title.title(), "company": company,
                    "source_url": source, "verification_status": "PUBLICLY_LISTED_UNVERIFIED"
                })
    return list(found.values())
