from __future__ import annotations
from config import load_projects

def choose_projects(categories: list[str], skills: list[str] | None = None, limit: int = 2) -> list[dict]:
    skills = {s.casefold() for s in (skills or [])}
    candidates = []
    for project in load_projects():
        if project.get("verification_status") != "VERIFIED":
            continue
        overlap = len(set(project.get("categories", [])) & set(categories))
        skill_overlap = len(skills & {s.casefold() for s in project.get("skills", []) + project.get("technologies", [])})
        if overlap or skill_overlap:
            candidates.append((overlap * 3 + skill_overlap, project))
    return [p for _, p in sorted(candidates, key=lambda item: item[0], reverse=True)[:limit]]

def recipient_greeting(contact: dict | None) -> str:
    if contact and contact.get("name") and contact.get("verification_status") == "VERIFIED":
        return f"Dear {contact['name']},"
    return "Hello,"

def audience_sentence(contact: dict | None) -> str:
    title = ((contact or {}).get("title") or "").casefold()
    if any(term in title for term in ("founder", "cto", "chief technology")):
        return "I am interested in practical engineering work where I can contribute code and learn from the team."
    if any(term in title for term in ("engineering manager", "data science manager", "technical manager")):
        return "I would welcome a conversation about the implementation details and engineering challenges behind this work."
    return "I am sharing a concise, role-specific summary for your consideration."
