from __future__ import annotations
import json
import ipaddress
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from models import Job
from .job_classifier import classify_title
from .company_discovery import IGNORED_DOMAINS

def _walk_jsonld(value: Any) -> list[dict]:
    found = []
    if isinstance(value, dict):
        typ = value.get("@type", [])
        if typ == "JobPosting" or (isinstance(typ, list) and "JobPosting" in typ):
            found.append(value)
        for child in value.values():
            found.extend(_walk_jsonld(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_walk_jsonld(child))
    return found

def _plain(value: Any) -> str:
    if isinstance(value, str):
        return BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    if isinstance(value, dict):
        return _plain(value.get("name") or value.get("addressLocality") or "")
    return ""

def parse_job_page(html: str, url: str, source_url: str = "") -> Job | None:
    soup = BeautifulSoup(html or "", "lxml")
    postings = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            postings.extend(_walk_jsonld(json.loads(tag.string or tag.get_text())))
        except (ValueError, TypeError):
            continue
    posting = postings[0] if postings else {}
    title = _plain(posting.get("title")) or (soup.title.get_text(" ", strip=True) if soup.title else "")
    description = _plain(posting.get("description"))
    if not description:
        main = soup.find("main") or soup.find("article") or soup.body
        description = main.get_text(" ", strip=True)[:16000] if main else ""
    if not title:
        return None
    organization = posting.get("hiringOrganization", {})
    company = _plain(organization.get("name")) if isinstance(organization, dict) else ""
    if not company:
        company = _company_from_title(title)
    location = ""
    locs = posting.get("jobLocation", [])
    if isinstance(locs, dict):
        locs = [locs]
    if isinstance(locs, list):
        location = ", ".join(filter(None, [_plain(x.get("address", {})) for x in locs if isinstance(x, dict)]))
    mode = str(posting.get("jobLocationType", ""))
    if not mode and "remote" in description.lower():
        mode = "Remote"
    employment = posting.get("employmentType", "")
    if isinstance(employment, list):
        employment = ", ".join(employment)
    skills = posting.get("skills", "")
    if isinstance(skills, str):
        required = [s.strip() for s in re.split(r"[,;]", skills) if s.strip()]
    elif isinstance(skills, list):
        required = [str(x) for x in skills]
    else:
        required = []
    url_value = posting.get("url") or url
    return Job(
        title=title[:250], company=company or urlparse(url).hostname or "Unknown company",
        url=url_value, source_url=source_url or url, source_name=urlparse(url).hostname or "",
        location=location, work_mode=mode, employment_type=str(employment),
        description=description[:20000], required_skills=required,
        experience=_plain(posting.get("experienceRequirements")),
        education=_plain(posting.get("educationRequirements")),
        deadline=str(posting.get("validThrough", "")), posted_date=str(posting.get("datePosted", "")),
        salary=_salary(posting.get("baseSalary")), application_method=url_value,
        categories=classify_title(title, description),
        status="VERIFIED" if postings else "DISCOVERED",
        verified_at=datetime.now(timezone.utc).isoformat(timespec="seconds") if postings else "",
        discovered_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))

def search_result_to_job(result: dict, query: str, resolve_url=None) -> Job | None:
    title = (result.get("title") or "").strip()
    url = (result.get("href") or result.get("url") or "").strip()
    body = (result.get("body") or result.get("snippet") or "").strip()
    if not title or not url:
        return None
    # Reject aggregator pages before resolving their links.
    if (re.search(r"^\s*\d[\d,]*\s+.*\b(?:job vacancies|vacancies|jobs? in|job listings)\b", title, re.I)
            or re.search(r"\b\d[\d,]*\s+vacancies\b", title, re.I)):
        return None
    parsed_before = urlparse(url)
    brave_cloak = ((parsed_before.hostname or "").casefold() in {"search.brave.com", "www.search.brave.com"}
                   and parsed_before.path.startswith("/go/v1/"))
    if resolve_url and (not parsed_before.scheme or brave_cloak):
        url = resolve_url(url, query)
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    if parsed.scheme not in {"http", "https"} or not host or host == "linkedin.com" or host.endswith(".linkedin.com"):
        return None
    try:
        if not ipaddress.ip_address(host).is_global:
            return None
    except ValueError:
        pass
    company = _company_from_title(title)
    if company == "Unknown company" and not any((parsed.hostname or "").lower().endswith(d) for d in IGNORED_DOMAINS):
        company = parsed.hostname or company
    return Job(title=title, company=company, url=url, source_url=url, source_name=parsed.hostname or "",
               description=body[:5000], categories=classify_title(title, body), status="DISCOVERED",
               discovered_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               raw={"query": query, "snippet": body})

def _company_from_title(title: str) -> str:
    clean = re.sub(r"^\s*Job Application for\s+", "", title, flags=re.I).strip()
    clean = re.sub(r"\s*[|\-\u2013\u2014]\s*(?:Indeed|Glassdoor|LinkedIn|Naukri|Internshala)\s*$",
                   "", clean, flags=re.I).strip()
    # Employer labels are explicit in many ATS result titles.
    if re.search(r"\bat\s+", clean, re.I):
        employer = re.split(r"\bat\s+", clean, flags=re.I)[-1].strip()
        if employer and len(employer) < 100:
            return employer[:160]
    for sep in (" - ", " | "):
        if sep in clean:
            parts = clean.split(sep)
            candidate = parts[-1].strip()
            if candidate and len(candidate) < 80:
                return candidate[:160]
    return "Unknown company"

def _salary(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(str(value.get(k, "")) for k in ("currency", "value") if value.get(k))
    return str(value or "")
