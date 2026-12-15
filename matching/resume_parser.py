from __future__ import annotations
import json
import logging
import hashlib
import re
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

def save_uploaded_resume(filename: str, content: bytes, category: str,
                         resumes_dir: Path = RESUMES_DIR, max_bytes: int = 10 * 1024 * 1024) -> Path:
    """Save a user-selected PDF under a unique local name without overwriting files."""
    from config import load_taxonomy
    available = load_taxonomy().get("categories", {})
    if category not in available:
        raise ValueError("Choose a supported role category before uploading a resume.")
    if not content or len(content) > max_bytes or not content.startswith(b"%PDF-"):
        raise ValueError("Upload a valid PDF smaller than 10 MB.")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(filename or "resume.pdf").stem).strip("_")[:50] or "resume"
    digest = hashlib.sha256(content).hexdigest()[:12]
    resumes_dir.mkdir(parents=True, exist_ok=True)
    target = resumes_dir / f"upload__{category}__{digest}_{stem}.pdf"
    if not target.exists():
        try:
            with target.open("xb") as handle:
                handle.write(content)
        except FileExistsError:
            pass
    return target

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
        configured_files = dict(RESUME_CATEGORIES)
        for path in self.resumes_dir.glob("upload__*.pdf") if self.resumes_dir.exists() else []:
            match = re.match(r"upload__([a-z0-9_]+)__", path.name)
            if match:
                configured_files[path.name] = match.group(1)
        for filename, category in configured_files.items():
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
