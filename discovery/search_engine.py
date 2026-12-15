from __future__ import annotations
import logging
import hashlib
import ipaddress
import json
import re
import time
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Iterator
from urllib.parse import urlencode, urljoin, urlsplit
import requests
from config import (MAX_RESULTS_PER_QUERY, REQUEST_TIMEOUT, SEARCH_BACKENDS,
                    SEARCH_CACHE_TTL_SECONDS, SEARCH_DELAY_SECONDS,
                    SEARCH_FAILURE_CACHE_TTL_SECONDS, USER_AGENT)
from database import connect, get_state, set_state

logger = logging.getLogger(__name__)

class SearchProvidersUnavailable(RuntimeError):
    """Every configured free provider failed or returned no parseable results."""

class SearchEngine:
    """DuckDuckGo text search adapter. Search failures are recorded and isolated."""
    def __init__(self, delay: float = SEARCH_DELAY_SECONDS, timeout: int = REQUEST_TIMEOUT):
        self.delay, self.timeout, self.last_request = delay, timeout, 0.0
        self.last_provider_status: dict[str, dict[str, str]] = {}

    @staticmethod
    def _query_key(query: str) -> str:
        normalized = " ".join(re.sub(r"\s+", " ", (query or "").casefold()).split())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def _cached(self, query: str, limit: int):
        try:
            with connect() as db:
                row = db.execute("SELECT result_json,expires_at FROM search_cache WHERE query_key=?",
                                 (self._query_key(query),)).fetchone()
            if row and datetime.fromisoformat(row["expires_at"]) > datetime.now(timezone.utc):
                cached = json.loads(row["result_json"])
                if cached.get("limit", 0) >= limit:
                    return cached.get("items", [])[:limit]
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError) as exc:
            logger.debug("Search cache read failed; continuing without it: %s", type(exc).__name__)
            return None
        return None

    def _save_cache(self, query: str, limit: int, items: list[dict], ttl_seconds: int | None = None) -> None:
        stamp = datetime.now(timezone.utc)
        ttl = SEARCH_CACHE_TTL_SECONDS if ttl_seconds is None else ttl_seconds
        try:
            with connect() as db:
                db.execute("""INSERT INTO search_cache(query_key,query_text,result_json,fetched_at,expires_at)
                    VALUES(?,?,?,?,?) ON CONFLICT(query_key) DO UPDATE SET query_text=excluded.query_text,
                    result_json=excluded.result_json,fetched_at=excluded.fetched_at,expires_at=excluded.expires_at""",
                    (self._query_key(query), query, json.dumps({"limit": limit, "items": items}), stamp.isoformat(),
                     (stamp + timedelta(seconds=ttl)).isoformat()))
        except (sqlite3.DatabaseError, OSError, TypeError):
            logger.debug("Search cache is unavailable; continuing without it.")

    def _perform_search(self, query: str, limit: int) -> list[dict]:
        from ddgs import DDGS
        errors = []
        backends = [item.strip() for item in SEARCH_BACKENDS.split(",") if item.strip()]
        for backend in backends:
            wait = self.delay - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                with DDGS(timeout=self.timeout) as ddgs:
                    # Isolate providers: DDGS can discard usable results when a
                    # different backend in a combined request raises an error.
                    items = [item for item in ddgs.text(query, max_results=limit, backend=backend)
                             if isinstance(item, dict)]
            except Exception as exc:
                self.last_request = time.monotonic()
                errors.append(f"{backend} ({type(exc).__name__})")
                self.last_provider_status[backend] = {"status": "error", "detail": type(exc).__name__}
                continue
            self.last_request = time.monotonic()
            if items:
                self.last_provider_status[backend] = {"status": "ok", "detail": f"{len(items)} result(s)"}
                return items[:limit]
            errors.append(f"{backend} (empty response)")
            self.last_provider_status[backend] = {"status": "empty", "detail": "No results returned"}
        raise SearchProvidersUnavailable(", ".join(errors) or "no providers configured")

    def _persist_provider_health(self) -> None:
        if not self.last_provider_status:
            return
        try:
            existing = json.loads(get_state("provider_health", "{}"))
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for backend, value in self.last_provider_status.items():
                existing[backend] = {**value, "checked_at": stamp}
            set_state("provider_health", json.dumps(existing, sort_keys=True))
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError):
            logger.debug("Could not persist search provider diagnostics.")

    @staticmethod
    def provider_health_snapshot() -> dict[str, dict[str, str]]:
        try:
            value = json.loads(get_state("provider_health", "{}"))
            return value if isinstance(value, dict) else {}
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError):
            return {}

    @staticmethod
    def _public_http_url(url: str) -> str:
        try:
            parts = urlsplit(url or "")
        except ValueError:
            return ""
        host = (parts.hostname or "").casefold().rstrip(".")
        if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
            return ""
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return ""
        try:
            if not ipaddress.ip_address(host).is_global:
                return ""
        except ValueError:
            pass
        return url

    def resolve_result_url(self, href: str, query: str) -> str:
        """Resolve Brave's current cloaked /go/v1 links without following redirects."""
        href = (href or "").strip()
        try:
            parts = urlsplit(href)
        except ValueError:
            return ""
        is_brave_cloak = ((parts.hostname or "").casefold() in {"search.brave.com", "www.search.brave.com"}
                          and parts.path.startswith("/go/v1/"))
        if parts.scheme and not is_brave_cloak:
            return self._public_http_url(href)
        if not is_brave_cloak and not href.startswith("/go/v1/"):
            return ""
        target = urljoin("https://search.brave.com/", href)
        referer = "https://search.brave.com/search?" + urlencode({"q": query, "source": "web"})
        headers = {"Referer": referer, "User-Agent": USER_AGENT}
        for method in (requests.head, requests.get):
            wait = self.delay - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                response = method(target, headers=headers, timeout=self.timeout, allow_redirects=False)
            except requests.RequestException as exc:
                self.last_request = time.monotonic()
                logger.info("Could not resolve a cloaked search result: %s", type(exc).__name__)
                continue
            self.last_request = time.monotonic()
            location = response.headers.get("Location", "")
            if location:
                resolved = self._public_http_url(urljoin(target, location))
                if resolved:
                    return resolved
        return ""

    def search(self, query: str, limit: int = MAX_RESULTS_PER_QUERY) -> list[dict]:
        cached = self._cached(query, limit)
        if cached is not None:
            return cached[:limit]
        wait = self.delay - (time.monotonic() - self.last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            items = self._perform_search(query, limit)
            self.last_request = time.monotonic()
            self._persist_provider_health()
            self._save_cache(query, limit, items)
            return items
        except SearchProvidersUnavailable as exc:
            self.last_request = time.monotonic()
            self._persist_provider_health()
            logger.info("No free search provider returned results for %r: %s", query, exc)
            self._save_cache(query, limit, [], SEARCH_FAILURE_CACHE_TTL_SECONDS)
            return []
        except Exception as exc:
            self.last_request = time.monotonic()
            self._persist_provider_health()
            logger.warning("Search failed for query %r: %s", query, exc)
            self._save_cache(query, limit, [], SEARCH_FAILURE_CACHE_TTL_SECONDS)
            return []

    def search_many(self, queries: list[str], per_query: int = MAX_RESULTS_PER_QUERY) -> Iterator[tuple[str, list[dict]]]:
        for query in queries:
            yield query, self.search(query, per_query)
