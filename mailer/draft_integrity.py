from __future__ import annotations
import hashlib
import json
from pathlib import Path

def content_fingerprint(draft: dict) -> str:
    resume_path = draft.get("resume_path") or ""
    attachment_hash = ""
    if resume_path:
        path = Path(resume_path)
        if path.is_file():
            attachment_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            attachment_hash = "MISSING"
    approved_content = {
        "draft_id": draft.get("id"),
        "job_id": draft.get("job_id"),
        "contact_id": draft.get("contact_id"),
        "recipient": (draft.get("recipient") or "").strip().casefold(),
        "subject": draft.get("subject") or "",
        "body": draft.get("body") or "",
        "resume_path": resume_path,
        "resume_sha256": attachment_hash,
    }
    payload = json.dumps(approved_content, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
