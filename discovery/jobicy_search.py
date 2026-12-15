"""Read-only client for Jobicy's public, no-key remote internship feed."""
from __future__ import annotations

import logging
import sqlite3
import time
import ipaddress
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from config import REQUEST_TIMEOUT, SEARCH_CACHE_TTL_SECONDS, USER_AGENT
from database import connect
from models import Job
from .job_classifier import classify_title
from .search_engine import SearchEngine

logger = logging.getLogger(__name__)

CACHE_QUERY = "source:jobicy:apac-internships"
API_URL = "https://jobicy.com/api/jobs"


class JobicySearch:
    """Fetch and cache recent APAC-eligible internships from Jobicy."""

    def __init__(self, timeout: int = REQUEST_TIMEOUT):
        self.timeout = timeout

    def _get(self, params: dict):
        transient = {202, 429, 500, 502, 503, 504}
        for attempt in range(3):
            try:
                response = requests.get(API_URL, params=params,
                                        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                                        timeout=self.timeout)
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(0.5 * (2 ** attempt))
                continue
            status = getattr(response, "status_code", 200)
            if status not in transient or attempt == 2:
                response.raise_for_status()
                return response
            retry_after = getattr(response, "headers", {}).get("Retry-After", "")
            try:
                wait = max(0.0, float(retry_after)) if retry_after else 0.5 * (2 ** attempt)
            except ValueError:
                try:
                    retry_time = parsedate_to_datetime(retry_after)
                    wait = max(0.0, (retry_time - datetime.now(retry_time.tzinfo or timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    wait = 0.5 * (2 ** attempt)
            if wait > 120:
                # Do not violate a long server cooldown by retrying early.
                response.raise_for_status()
                raise requests.HTTPError(f"Jobicy requested a {wait:.0f}s cooldown; retry was deferred.")
            time.sleep(wait)
        raise requests.RequestException("Jobicy request retries were exhausted")

    def fetch(self) -> list[Job]:
        cache = SearchEngine(delay=0, timeout=self.timeout)
        cached = cache._cached(CACHE_QUERY, 100)
        if cached is not None:
            return [job for item in cached if (job := self._to_job(item)) is not None]
        try:
            response = self._get({"count": 100, "geo": "apac", "type": "internship"})
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Jobicy response was not a JSON object")
            if payload.get("success") is False:
                raise ValueError(str(payload.get("error") or "Jobicy reported an unsuccessful response"))
            items = payload.get("jobs", [])
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise ValueError("Jobicy response did not contain a valid jobs list")
            cache._save_cache(CACHE_QUERY, 100, items, min(SEARCH_CACHE_TTL_SECONDS, 3600))
            return [job for item in items if (job := self._to_job(item)) is not None]
        except (requests.RequestException, ValueError, TypeError, sqlite3.DatabaseError) as exc:
            logger.warning("Jobicy public internship feed unavailable: %s", type(exc).__name__)
            return []

    @staticmethod
    def _public_link(value: str) -> str:
        try:
            parts = urlsplit(value or "")
        except ValueError:
            return ""
        host = (parts.hostname or "").casefold().rstrip(".")
        if (parts.scheme not in {"https", "http"} or not host or parts.username or parts.password
                or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))):
            return ""
        try:
            if not ipaddress.ip_address(host).is_global:
                return ""
        except ValueError:
            pass
        return value

    @staticmethod
    def _to_job(item: dict) -> Job | None:
        if not isinstance(item, dict):
            return None
        title = str(item.get("jobTitle") or "").strip()
        company = str(item.get("companyName") or "").strip()
        url = str(item.get("url") or "").strip()
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        host = (parts.hostname or "").casefold().removeprefix("www.")
        if not title or not company or parts.scheme != "https" or host != "jobicy.com" or not JobicySearch._public_link(url):
            return None
        description = BeautifulSoup(str(item.get("jobDescription") or ""), "html.parser").get_text(" ", strip=True)
        excerpt = str(item.get("jobExcerpt") or "").strip()
        if excerpt and excerpt.casefold() not in description.casefold():
            description = f"{excerpt} {description}".strip()
        job_types = item.get("jobType") or []
        if isinstance(job_types, str):
            job_types = [job_types]
        salary_parts = [str(item.get(k)) for k in ("salaryCurrency", "salaryMin", "salaryMax", "salaryPeriod")
                        if item.get(k) not in (None, "")]
        application_url = str(item.get("applyUrl") or item.get("applicationUrl") or url).strip()
        application_url = JobicySearch._public_link(application_url)
        return Job(
            title=title[:250], company=company[:200], url=url, source_url=url,
            source_name="Jobicy public feed", location=str(item.get("jobGeo") or "APAC"),
            work_mode="Remote", employment_type=", ".join(map(str, job_types)),
            description=description[:20000], deadline=str(item.get("expiryDate") or ""),
            posted_date=str(item.get("pubDate") or ""), salary=" ".join(salary_parts),
            application_method="Direct application link" if application_url else "",
            application_url=application_url, categories=classify_title(title, description),
            status="DISCOVERED", discovered_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            raw={"source": "Jobicy", "source_id": str(item.get("id") or "")})

    @staticmethod
    def supports_location(job: Job, requested: str | None) -> bool:
        if not requested:
            return True
        geo = (job.location or "").casefold()
        query = requested.casefold()
        if any(term in geo for term in ("anywhere", "worldwide", "global")) or query in geo:
            return True
        india_places = ("india", "pune", "mumbai", "bengaluru", "bangalore", "hyderabad",
                        "chennai", "gurgaon", "gurugram", "noida", "delhi", "remote")
        return any(term in query for term in india_places) and any(term in geo for term in ("india", "asia", "apac"))
