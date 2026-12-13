"""Read-only adapters for publicly exposed Greenhouse and Lever job board endpoints."""
from __future__ import annotations
import logging
import time
from urllib.parse import urlparse
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from config import ATS_DELAY_SECONDS, REQUEST_TIMEOUT, USER_AGENT
from models import Job
from .job_classifier import classify_title

logger = logging.getLogger(__name__)

class PublicATSSearch:
    def __init__(self, timeout: int = REQUEST_TIMEOUT):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        retry = Retry(total=2, connect=2, read=1, status=2, backoff_factor=0.4,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset({"GET"}), respect_retry_after_header=False)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.timeout = timeout
        self.delay = ATS_DELAY_SECONDS
        self._last_request = 0.0

    def _get(self, url: str, **kwargs):
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            return self.session.get(url, timeout=self.timeout, **kwargs)
        finally:
            self._last_request = time.monotonic()

    def handles_from_urls(self, urls: list[str]) -> tuple[set[str], set[str]]:
        greenhouse, lever = set(), set()
        for url in urls:
            parsed = urlparse(url)
            pieces = [p for p in parsed.path.split("/") if p]
            host = (parsed.hostname or "").lower()
            if host.endswith("greenhouse.io") and pieces:
                greenhouse.add(pieces[0])
            if host == "jobs.lever.co" and pieces:
                lever.add(pieces[0])
        return greenhouse, lever

    def fetch(self, urls: list[str]) -> list[Job]:
        greenhouse, lever = self.handles_from_urls(urls)
        jobs: list[Job] = []
        for board in sorted(greenhouse):
            try:
                response = self._get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
                                     params={"content": "true"})
                if response.status_code != 200:
                    continue
                for item in response.json().get("jobs", []):
                    jobs.append(self._greenhouse(board, item))
            except (requests.RequestException, ValueError) as exc:
                logger.info("Greenhouse public board %s unavailable: %s", board, exc)
        for site in sorted(lever):
            try:
                response = self._get(f"https://api.lever.co/v0/postings/{site}", params={"mode": "json"})
                if response.status_code != 200:
                    continue
                for item in response.json():
                    jobs.append(self._lever(site, item))
            except (requests.RequestException, ValueError) as exc:
                logger.info("Lever public board %s unavailable: %s", site, exc)
        return jobs

    @staticmethod
    def _greenhouse(board: str, item: dict) -> Job:
        departments = item.get("departments") or []
        location = item.get("location", {}).get("name", "")
        return Job(title=item.get("title", ""), company=board.replace("-", " ").title(),
                   url=item.get("absolute_url", ""), source_url=item.get("absolute_url", ""),
                   source_name="Greenhouse public board", location=location,
                   description=item.get("content", ""), categories=classify_title(item.get("title", ""), item.get("content", "")),
                   employment_type="Internship" if "intern" in item.get("title", "").lower() else "",
                   status="VERIFIED", verified_at=str(item.get("updated_at", "")),
                   raw={"department": departments})

    @staticmethod
    def _lever(site: str, item: dict) -> Job:
        categories = item.get("categories") or {}
        location = categories.get("location", "")
        description = " ".join(str(item.get(k, "")) for k in ("description", "descriptionPlain", "additional"))
        return Job(title=item.get("text", ""), company=site.replace("-", " ").title(),
                   url=item.get("hostedUrl", ""), source_url=item.get("hostedUrl", ""),
                   source_name="Lever public board", location=location,
                   work_mode=categories.get("commitment", ""), employment_type=categories.get("commitment", ""),
                   description=description, categories=classify_title(item.get("text", ""), description),
                   status="VERIFIED", verified_at=str(item.get("createdAt", "")))
