from __future__ import annotations
from .skill_matcher import normalize

def select_resume(job_categories: list[str], job_skills: list[str], resumes: list[dict]) -> dict | None:
    if not resumes:
        return None
    best, best_score = None, -1
    skill_set = {normalize(s) for s in job_skills}
    for resume in resumes:
        category_score = 3 if resume.get("category") in job_categories else 0
        overlap = len(skill_set & {normalize(s) for s in resume.get("skills", [])})
        score = category_score + overlap
        if score > best_score:
            best, best_score = resume, score
    if best_score <= 0 or best is None:
        return None
    selected = dict(best)
    selected["review_required"] = not bool(selected.get("skills"))
    return selected
