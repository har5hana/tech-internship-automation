from __future__ import annotations
import logging
import time
import urllib.robotparser
from urllib.parse import urlparse
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
from config import REQUEST_TIMEOUT, SEARCH_DELAY_SECONDS, USER_AGENT
from .job_extractor import parse_job_page

logger = logging.getLogger(__name__)

class CareerPageScraper:
    def __init__(self, timeout: int = REQUEST_TIMEOUT, delay: float = SEARCH_DELAY_SECONDS):
        self.timeout, self.delay = timeout, delay
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        retry = Retry(total=2, connect=2, read=1, status=2, backoff_factor=0.4,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset({"GET"}), respect_retry_after_header=False)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self._last_request = 0.0
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}

    def _allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        if root not in self._robots:
            parser = urllib.robotparser.RobotFileParser()
            parser.set_url(root + "/robots.txt")
            try:
                response = self.session.get(root + "/robots.txt", timeout=self.timeout)
                self._last_request = time.monotonic()
                if response.status_code != 200:
                    logger.info("Cannot confirm robots policy for %s (HTTP %s)", root, response.status_code)
                    return False
                parser.parse(response.text.splitlines())
            except requests.RequestException as exc:
                # Fail closed when robots rules cannot be checked.
                logger.info("Cannot read robots rules for %s: %s", root, exc)
                return False
            self._robots[root] = parser
        return self._robots[root].can_fetch(USER_AGENT, url)

    def fetch(self, url: str) -> tuple[int, str]:
        if not url.startswith(("http://", "https://")) or not self._allowed(url):
            return 0, ""
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            response = self.session.get(url, timeout=self.timeout, allow_redirects=True)
            self._last_request = time.monotonic()
            if response.status_code in (403, 404, 429) or response.status_code >= 500:
                return response.status_code, ""
            response.raise_for_status()
            return response.status_code, response.text[:1_000_000]
        except requests.RequestException as exc:
            logger.info("Page fetch failed for %s: %s", url, exc)
            return 0, ""

    def inspect_job(self, url: str, source_url: str = ""):
        status, html = self.fetch(url)
        if status != 200:
            return None
        job = parse_job_page(html, url, source_url)
        # A page title alone can describe a company page or search page. Require
        # the structured JobPosting evidence recognized by parse_job_page.
        return job if job and job.status == "VERIFIED" else None

    def links(self, url: str) -> list[tuple[str, str]]:
        status, html = self.fetch(url)
        if status != 200:
            return []
        soup = BeautifulSoup(html, "lxml")
        return [(a.get_text(" ", strip=True), a.get("href", "")) for a in soup.find_all("a", href=True)]
