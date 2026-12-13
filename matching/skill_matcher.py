from __future__ import annotations
import re
from config import load_skills

def normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9+#.]+", " ", (value or "").casefold()).strip()

def extract_skills(text: str, skills: list[dict] | None = None) -> list[str]:
    text_norm = f" {normalize(text)} "
    found = []
    for skill in skills if skills is not None else load_skills().get("skills", []):
        name = skill.get("name", "")
        variants = [name, *skill.get("aliases", [])]
        if any(f" {normalize(v)} " in text_norm for v in variants if v):
            found.append(name)
    return list(dict.fromkeys(found))

def match_skills(job_text: str, profile_skills: list[str], required: list[str] | None = None,
                 preferred: list[str] | None = None) -> tuple[list[str], list[str], list[str]]:
    required_list = list(dict.fromkeys(required or extract_skills(job_text)))
    preferred_list = list(dict.fromkeys(preferred or []))
    known = {normalize(x): x for x in profile_skills}
    matches = [s for s in required_list if normalize(s) in known]
    missing = [s for s in required_list if normalize(s) not in known]
    # Preferred skill gaps stay visible separately in the caller's description and don't reject a role.
    return matches, missing, required_list
