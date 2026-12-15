from __future__ import annotations
import json
import ipaddress
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from models import Job
from .job_classifier import classify_title

def _walk_jsonld(value: Any) -> list[dict]:
    found = []
    if isinstance(value, dict):
        typ = value.get("@type", [])
        types = typ if isinstance(typ, list) else [typ]
        if any(str(item).rstrip("/").rsplit("/", 1)[-1].casefold() == "jobposting" for item in types):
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
        pieces = [value.get(key) for key in ("name", "streetAddress", "addressLocality", "addressRegion", "addressCountry")]
        return ", ".join(dict.fromkeys(_plain(piece) for piece in pieces if piece))
    return ""

def _safe_http_link(value: Any, base_url: str = "") -> str:
    if isinstance(value, dict):
        value = value.get("url") or value.get("urlTemplate") or ""
    try:
        link = urljoin(base_url, str(value or "").strip())
        parts = urlparse(link)
    except ValueError:
        return ""
    host = (parts.hostname or "").casefold().rstrip(".")
    if (parts.scheme not in {"http", "https"} or not host or parts.username or parts.password
            or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))):
        return ""
    try:
        if not ipaddress.ip_address(host).is_global:
            return ""
    except ValueError:
        pass
    return link

def _application_link(posting: dict, soup: BeautifulSoup, page_url: str) -> str:
    actions = posting.get("potentialAction", [])
    if not isinstance(actions, list):
        actions = [actions]
    for action in actions:
        if not isinstance(action, dict):
            continue
        action_type = action.get("@type", [])
        if action_type == "ApplyAction" or "ApplyAction" in (action_type if isinstance(action_type, list) else []):
            target = _safe_http_link(action.get("target"), page_url)
            if target:
                return target
    for anchor in soup.find_all("a", href=True):
        label = " ".join((anchor.get_text(" ", strip=True), str(anchor.get("aria-label", "")))).casefold()
        if re.search(r"\b(apply|application form|submit application)\b", label):
            target = _safe_http_link(anchor["href"], page_url)
            if target:
                return target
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
    url_value = _safe_http_link(posting.get("url") or url) or url
    application_url = _application_link(posting, soup, url)
    skills = posting.get("skills", "")
    if isinstance(skills, str):
        required = [s.strip() for s in re.split(r"[,;\n]", skills) if s.strip()]
    elif isinstance(skills, list):
        required = [_plain(item) for item in skills if _plain(item)]
    elif isinstance(skills, dict):
        required = [_plain(skills)]
    else:
        required = []
    return Job(
        title=title[:250], company=company or "Unknown company",
        url=url_value, source_url=source_url or url, source_name=urlparse(url).hostname or "",
        location=location, work_mode=mode, employment_type=str(employment),
        description=description[:20000], required_skills=required,
        experience=_plain(posting.get("experienceRequirements")),
        education=_plain(posting.get("educationRequirements")),
        deadline=str(posting.get("validThrough", "")), posted_date=str(posting.get("datePosted", "")),
        salary=_salary(posting.get("baseSalary")), application_method="Direct application link" if application_url else "",
        application_url=application_url,
        categories=classify_title(title, description),
        status="VERIFIED" if postings else "DISCOVERED",
        verified_at=datetime.now(timezone.utc).isoformat(timespec="seconds") if postings else "",
        discovered_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))

def search_result_to_job(result: dict, query: str, resolve_url=None) -> Job | None:
    title = str(result.get("title") or "").strip()
    url = str(result.get("href") or result.get("url") or "").strip()
    body = str(result.get("body") or result.get("snippet") or "").strip()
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
    url = _safe_http_link(url)
    if not url:
        return None
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    if parsed.scheme not in {"http", "https"} or not host or host == "linkedin.com" or host.endswith(".linkedin.com"):
        return None
    path_parts = [part.casefold() for part in parsed.path.split("/") if part]
    generic_last_parts = {"jobs", "careers", "career", "internships", "job-openings", "open-roles",
                          "positions", "search", "job-search", "departments", "teams"}
    if not path_parts or path_parts[-1] in generic_last_parts:
        return None
    try:
        if not ipaddress.ip_address(host).is_global:
            return None
    except ValueError:
        pass
    company = _company_from_title(title)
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
    parts = re.split(r"\s+[|–—-]\s+", clean)
    if len(parts) > 1:
        candidate = parts[-1].strip()
        if (candidate and len(candidate) < 80
                and not re.search(r"\b(?:jobs?|careers?|internships?|job search|open positions|indeed|glassdoor|linkedin|naukri|greenhouse|lever|workday)\b",
                                  candidate, re.I)):
            return candidate[:160]
    return "Unknown company"

def _salary(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(str(value.get(k, "")) for k in ("currency", "value") if value.get(k))
    return str(value or "")
