from __future__ import annotations
from urllib.parse import urlparse
from .job_board_search import build_queries
from .search_engine import SearchEngine

IGNORED_DOMAINS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "naukri.com", "wellfound.com",
    "google.com", "duckduckgo.com", "facebook.com", "instagram.com", "x.com",
    "youtube.com", "greenhouse.io", "lever.co", "workday.com", "myworkdayjobs.com",
    "smartrecruiters.com", "ashbyhq.com", "workable.com", "jobvite.com", "icims.com",
    "taleo.net", "ziprecruiter.com", "monster.com", "amazonaws.com",
}

def official_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if not host or any(host == d or host.endswith("." + d) for d in IGNORED_DOMAINS):
        return ""
    return host

class CompanyDiscovery:
    def __init__(self, engine: SearchEngine | None = None):
        self.engine = engine or SearchEngine()

    def discover(self, category: str | None = None, limit: int = 20):
        queries = build_queries(category, "India", all_roles=category is None, max_queries=min(limit, 12))
        seen = {}
        for query, items in self.engine.search_many(queries, per_query=10):
            for item in items:
                url = item.get("href") or item.get("url") or ""
                domain = official_domain(url)
                if not domain:
                    continue
                name = (item.get("title") or domain).split(" - ")[0].split(" | ")[0].strip()
                if name.lower() not in ("careers", "jobs", "internships", "job search"):
                    seen.setdefault(domain, {"name": name, "domain": domain, "website": f"https://{domain}",
                                             "source_url": url, "query": query})
            if len(seen) >= limit:
                break
        return list(seen.values())[:limit]
