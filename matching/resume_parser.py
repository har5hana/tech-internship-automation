from __future__ import annotations
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from config import RESUMES_DIR, EXPORTS_DIR, ensure_directories, load_skills
from .skill_matcher import extract_skills

logger = logging.getLogger(__name__)
RESUME_CATEGORIES = {
    "resume_data_analytics.pdf": "data_analytics",
    "resume_ai_ml.pdf": "ai_ml",
    "resume_data_science.pdf": "data_science",
    "resume_data_engineering.pdf": "data_engineering",
    "resume_software_development.pdf": "software",
    "resume_full_stack.pdf": "full_stack",
    "resume_python_developer.pdf": "backend",
    "resume_cloud_devops.pdf": "cloud_devops",
    "resume_cybersecurity.pdf": "cybersecurity",
    "resume_universal_tech.pdf": "software",
}

def extract_pdf_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except Exception as exc:
        logger.warning("Unable to parse resume %s: %s", path.name, exc)
        return ""

class ResumeParser:
    def __init__(self, resumes_dir: Path = RESUMES_DIR, exports_dir: Path | None = None):
        self.resumes_dir = resumes_dir
        self.exports_dir = exports_dir or (
            EXPORTS_DIR if resumes_dir.resolve() == RESUMES_DIR.resolve() else resumes_dir / "exports")

    def scan(self) -> dict:
        ensure_directories()
        available, missing = [], []
        for filename, category in RESUME_CATEGORIES.items():
            path = self.resumes_dir / filename
            if not path.exists():
                missing.append({"filename": filename, "category": category})
                continue
            text = extract_pdf_text(path)
            skills = extract_skills(text)
            available.append({"path": str(path.resolve()), "filename": filename, "category": category,
                              "text": text, "skills": skills, "scanned_at": datetime.now(timezone.utc).isoformat()})
        coverage = sorted(set(RESUME_CATEGORIES.values()) - {r["category"] for r in available})
        review_required = [{"filename": r["filename"], "path": r["path"], "reason": "No extractable PDF text"}
                           for r in available if not r["text"]]
        report = {"available": [{k: v for k, v in r.items() if k != "text"} for r in available],
                  "missing": missing, "coverage_gaps": coverage, "review_required": review_required,
                  "recommendation": "Add authentic role-specific PDFs for the listed coverage gaps.",
                  "generated_at": datetime.now(timezone.utc).isoformat()}
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        (self.exports_dir / "missing_resumes.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return {"resumes": available, "report": report}
