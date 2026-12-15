"""Read-only adapters for publicly exposed Greenhouse and Lever job board endpoints."""
from __future__ import annotations
import logging
import re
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
                      allowed_methods=frozenset({"GET"}), respect_retry_after_header=True)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.timeout = timeout
        self.delay = ATS_DELAY_SECONDS
        self._last_request = 0.0
        self._board_cache: dict[tuple[str, str], tuple[bool, list[dict]]] = {}
        self._lever_eu: set[str] = set()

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
        self._lever_eu = set()
        for url in urls:
            parsed = urlparse(url)
            pieces = [p for p in parsed.path.split("/") if p]
            host = (parsed.hostname or "").lower()
            if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"} and len(pieces) >= 3 and pieces[1] == "jobs":
                greenhouse.add(pieces[0])
            if host in {"jobs.lever.co", "jobs.eu.lever.co"} and len(pieces) >= 2:
                lever.add(pieces[0])
                if host == "jobs.eu.lever.co":
                    self._lever_eu.add(pieces[0])
        return greenhouse, lever

    def inspect_url(self, url: str) -> tuple[bool, Job | None]:
        """Check a known direct listing against the employer's public ATS feed.

        The boolean distinguishes an unavailable/unsupported board from a
        reachable feed where the requested posting is no longer published.
        """
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").casefold()
        parts = [part for part in parsed.path.split("/") if part]
        if parsed.scheme != "https":
            return False, None
        greenhouse = re.match(r"^/([^/]+)/jobs/(\d+)(?:/|$)", parsed.path)
        if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"} and greenhouse:
            board, wanted_id = greenhouse.group(1), greenhouse.group(2)
            checked, jobs = self._greenhouse_board(board)
            if not checked:
                return False, None
            item = next((row for row in jobs if str(row.get("id")) == wanted_id), None)
            return True, self._greenhouse(board, item) if item else None
        if host in {"jobs.lever.co", "jobs.eu.lever.co"} and len(parts) >= 2:
            board, wanted_id = parts[0], parts[1]
            checked, jobs = self._lever_board(board, eu=(host == "jobs.eu.lever.co"))
            if not checked:
                return False, None
            item = next((row for row in jobs if str(row.get("id")) == wanted_id
                         or url.rstrip("/").casefold() == str(row.get("hostedUrl", "")).rstrip("/").casefold()), None)
            return True, self._lever(board, item) if item else None
        return False, None

    def _greenhouse_board(self, board: str) -> tuple[bool, list[dict]]:
        key = ("greenhouse", board.casefold())
        if key in self._board_cache:
            return self._board_cache[key]
        try:
            response = self._get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
                                 params={"content": "true"})
            if response.status_code != 200:
                return False, []
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                return False, []
            jobs = payload["jobs"]
            if not all(isinstance(job, dict) for job in jobs):
                return False, []
            result = (True, jobs)
            self._board_cache[key] = result
            return result
        except (requests.RequestException, ValueError) as exc:
            logger.info("Greenhouse verification unavailable for %s: %s", board, type(exc).__name__)
            return False, []

    def _lever_board(self, board: str, eu: bool = False) -> tuple[bool, list[dict]]:
        key = ("lever-eu" if eu else "lever", board.casefold())
        if key in self._board_cache:
            return self._board_cache[key]
        api_host = "api.eu.lever.co" if eu else "api.lever.co"
        try:
            response = self._get(f"https://{api_host}/v0/postings/{board}", params={"mode": "json"})
            if response.status_code != 200:
                return False, []
            payload = response.json()
            if not isinstance(payload, list) or not all(isinstance(job, dict) for job in payload):
                return False, []
            result = (True, payload)
            self._board_cache[key] = result
            return result
        except (requests.RequestException, ValueError) as exc:
            logger.info("Lever verification unavailable for %s: %s", board, type(exc).__name__)
            return False, []

    def fetch(self, urls: list[str]) -> list[Job]:
        greenhouse, lever = self.handles_from_urls(urls)
        jobs: list[Job] = []
        for board in sorted(greenhouse):
            try:
                checked, items = self._greenhouse_board(board)
                if not checked:
                    continue
                for item in items:
                    job = self._greenhouse(board, item)
                    if job.title and job.url:
                        jobs.append(job)
            except (requests.RequestException, ValueError) as exc:
                logger.info("Greenhouse public board %s unavailable: %s", board, exc)
        for site in sorted(lever):
            try:
                checked, items = self._lever_board(site, eu=site in self._lever_eu)
                if not checked:
                    continue
                for item in items:
                    job = self._lever(site, item)
                    if job.title and job.url:
                        jobs.append(job)
            except (requests.RequestException, ValueError) as exc:
                logger.info("Lever public board %s unavailable: %s", site, exc)
        return jobs

    @staticmethod
    def _greenhouse(board: str, item: dict) -> Job:
        from .job_extractor import _safe_http_link
        departments = item.get("departments") or []
        location_data = item.get("location")
        location = str(location_data.get("name") or "") if isinstance(location_data, dict) else ""
        url = _safe_http_link(item.get("absolute_url", ""))
        title = str(item.get("title") or "")
        content = str(item.get("content") or "")
        return Job(title=title, company="Unknown company",
                   url=url, source_url=url,
                   source_name="Greenhouse public board", location=location,
                   description=content, categories=classify_title(title, content),
                   employment_type="Internship" if "intern" in title.lower() else "",
                   application_url=url,
                   status="VERIFIED", verified_at=str(item.get("updated_at", "")),
                   raw={"department": departments})

    @staticmethod
    def _lever(site: str, item: dict) -> Job:
        from .job_extractor import _safe_http_link
        categories = item.get("categories")
        categories = categories if isinstance(categories, dict) else {}
        location = categories.get("location", "")
        from bs4 import BeautifulSoup
        description = item.get("descriptionPlain") or BeautifulSoup(
            str(item.get("description", "")), "html.parser").get_text(" ", strip=True)
        additional = item.get("additionalPlain") or BeautifulSoup(
            str(item.get("additional", "")), "html.parser").get_text(" ", strip=True)
        description = " ".join(part for part in (description, additional) if part)
        url = _safe_http_link(item.get("hostedUrl", ""))
        title = str(item.get("text") or "")
        application_url = _safe_http_link(item.get("applyUrl") or url)
        return Job(title=title, company="Unknown company",
                   url=url, source_url=url,
                   source_name="Lever public board", location=location,
                   work_mode=categories.get("workplaceType", ""), employment_type=categories.get("commitment", ""),
                   description=description, categories=classify_title(title, description),
                   application_url=application_url,
                   status="VERIFIED", verified_at=str(item.get("createdAt", "")))
