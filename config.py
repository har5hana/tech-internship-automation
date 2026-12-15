"""Central, editable configuration for the local internship workspace."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RESUMES_DIR = ROOT / "resumes"
EXPORTS_DIR = ROOT / "exports"
LOGS_DIR = ROOT / "logs"
TESTS_DIR = ROOT / "tests"
_database_override = os.getenv("TIA_DATABASE", "").strip()
DB_PATH = Path(_database_override).expanduser() if _database_override else ROOT / "data" / "internships.sqlite3"
PROFILE_PATH = DATA_DIR / "profile.json"
TAXONOMY_PATH = DATA_DIR / "role_taxonomy.json"
SKILLS_PATH = DATA_DIR / "skills.json"
PROJECTS_PATH = DATA_DIR / "projects.json"
BLACKLIST_PATH = DATA_DIR / "blacklist.csv"

TIMEZONE = "Asia/Kolkata"
REQUEST_TIMEOUT = 15
SEARCH_DELAY_SECONDS = 3.0
ATS_DELAY_SECONDS = 1.5
SEARCH_CACHE_TTL_SECONDS = 21600
SEARCH_FAILURE_CACHE_TTL_SECONDS = 300
# Try the currently reliable Bing adapter first, then isolated fallbacks. The
# caller runs each engine independently so one blocked parser cannot erase the
# results returned by another provider.
SEARCH_BACKENDS = "bing,duckduckgo,startpage,brave,mojeek"
MAX_SEARCH_QUERIES = 45
MAX_RESULTS_PER_QUERY = 12
MAX_COMPANIES_PER_ENRICH_RUN = 30
USER_AGENT = "TechInternshipAutomation/1.0 (personal career-page review)"

MATCH_WEIGHTS = {
    "skills": 0.27,
    "projects": 0.23,
    "resume": 0.18,
    "experience": 0.08,
    "role": 0.14,
    "location": 0.05,
    "eligibility": 0.05,
}

DEFAULT_DAILY_EMAIL_CAP = 3
MIN_EMAIL_DELAY_SECONDS = 120
APPROVAL_MAX_AGE_DAYS = 7
BUSINESS_HOURS_START = 9
BUSINESS_HOURS_END = 17
REQUIRE_APPROVAL = True
DRAFT_ONLY = True
GLOBAL_PAUSE_FILE = ROOT / "PAUSED"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
LOG_LEVEL = os.getenv("TIA_LOG_LEVEL", "INFO").upper()

EXCLUDED_ROLE_TERMS = [
    "human resources intern", "hr intern", "sales intern", "telecaller",
    "content writer", "social media intern", "graphic designer",
    "customer support intern", "business development intern",
]

def ensure_directories() -> None:
    for path in (DATA_DIR, RESUMES_DIR, EXPORTS_DIR, LOGS_DIR, TESTS_DIR, DB_PATH.parent):
        path.mkdir(parents=True, exist_ok=True)
    for package in ("discovery", "enrichment", "matching", "outreach", "mailer", "tracking", "dashboard"):
        (ROOT / package).mkdir(parents=True, exist_ok=True)

def load_json(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default

def load_profile() -> dict[str, Any]:
    return load_json(PROFILE_PATH, {})

def load_taxonomy() -> dict[str, Any]:
    return load_json(TAXONOMY_PATH, {"categories": {}})

def load_skills() -> dict[str, Any]:
    return load_json(SKILLS_PATH, {"skills": []})

def load_projects() -> list[dict[str, Any]]:
    result = load_json(PROJECTS_PATH, {"projects": []})
    return result.get("projects", [])

def secret(name: str, default: str = "") -> str:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    return os.getenv(name, default)
