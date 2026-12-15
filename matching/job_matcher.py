from __future__ import annotations
import re
from config import load_profile, load_projects
from models import MatchResult
from .ranking import weighted_score
from .resume_matcher import select_resume
from .skill_matcher import extract_skills, match_skills, normalize

def _value(job, key, default=""):
    return job.get(key, default) if isinstance(job, dict) else getattr(job, key, default)

def _explicit_years(text: str) -> float | None:
    """Read only explicit numeric year statements; never estimate from dates."""
    values = re.findall(r"(?<!\w)(\d+(?:\.\d+)?)\s*\+?\s+years?\b", text or "", re.I)
    return max((float(value) for value in values), default=None)

def match_job(job, resumes: list[dict] | None = None, profile: dict | None = None,
              projects: list[dict] | None = None) -> MatchResult:
    profile = profile or load_profile()
    projects = projects if projects is not None else load_projects()
    title, description = _value(job, "title"), _value(job, "description")
    categories = _value(job, "categories", []) or []
    required = _value(job, "required_skills", []) or []
    preferred = _value(job, "preferred_skills", []) or []
    mentioned_skills = extract_skills(f"{title} {description}")
    # If a listing exposes no structured requirement labels, keyword matches are
    # treated as required for scoring and should be reviewed in the source.
    if required or preferred:
        required_skills = list(dict.fromkeys(required))
        preferred_skills = list(dict.fromkeys(preferred))
        job_skills = list(dict.fromkeys(required_skills + preferred_skills))
    else:
        required_skills = mentioned_skills
        preferred_skills = []
        job_skills = mentioned_skills
    resume_skills = [skill for resume_item in (resumes or []) for skill in resume_item.get("skills", [])]
    profile_skills = list(dict.fromkeys([*profile.get("skills", []), *resume_skills]))
    matching, missing, _ = match_skills(description, profile_skills, required=required_skills)
    profile_norm = {normalize(skill) for skill in profile_skills}
    missing_preferred = [skill for skill in preferred_skills if normalize(skill) not in profile_norm]
    matched_preferred = [skill for skill in preferred_skills if normalize(skill) in profile_norm]
    if required_skills:
        required_pct = len(matching) / len(required_skills) * 100
        preferred_pct = len(matched_preferred) / len(preferred_skills) * 100 if preferred_skills else required_pct
        skill_pct = required_pct * 0.8 + preferred_pct * 0.2
    elif preferred_skills:
        skill_pct = 50 + 0.5 * len(matched_preferred) / len(preferred_skills) * 100
    else:
        skill_pct = 30

    verified_projects = [p for p in projects if p.get("verification_status") == "VERIFIED"]
    relevant_projects = []
    for project in verified_projects:
        p_categories = set(project.get("categories", []))
        p_skills = {normalize(s) for s in project.get("skills", []) + project.get("technologies", [])}
        overlap = p_categories.intersection(categories) or p_skills.intersection({normalize(s) for s in job_skills})
        if overlap:
            relevant_projects.append(project)
    project_pct = min(100, 35 * len(relevant_projects))
    resume = select_resume(categories, job_skills, resumes or [])
    resume_pct = 50 if resume and resume.get("skills") else (25 if resume else 0)
    if resume:
        resume_pct = min(100, resume_pct + 10 * len({normalize(s) for s in resume.get("skills", [])}
                                                    & {normalize(s) for s in job_skills}))
    job_text = (f"{title} {description}").lower()
    role_pct = 100 if categories else 0
    preferred_locations = profile.get("preferred_locations", [])
    location = _value(job, "location", "")
    location_pct = 80 if any(loc.lower() in location.lower() for loc in preferred_locations) else (
        70 if "india" in location.lower() else 45 if not location else 20)
    eligibility = []
    required_years = _explicit_years(_value(job, "experience", "") + " " + description)
    resume_text = " ".join(str(item.get("text", "")) for item in (resumes or []))
    candidate_years = _explicit_years(resume_text)
    if required_years is None:
        experience_pct = 75.0  # No numeric experience threshold was published.
        experience_reason = "The listing did not state a numeric years-of-experience requirement."
    elif candidate_years is None:
        experience_pct = 25.0
        experience_reason = (f"The listing asks for {required_years:g}+ year(s); the available resume text "
                             "does not state a numeric experience duration.")
        eligibility.append("The listing has a numeric experience requirement that the available resume text does not confirm.")
    elif candidate_years >= required_years:
        experience_pct = 100.0
        experience_reason = (f"Resume text explicitly states {candidate_years:g} year(s); the listing asks for "
                             f"{required_years:g}+ year(s).")
    else:
        experience_pct = 35.0
        experience_reason = (f"Resume text explicitly states {candidate_years:g} year(s); the listing asks for "
                             f"{required_years:g}+ year(s).")
        eligibility.append("The resume's explicit experience duration is below the listing's stated requirement.")
    if not any(term in job_text for term in ("intern", "internship", "trainee", "fresher")):
        eligibility.append("Listing does not clearly state internship or entry-level status.")
    eligibility_pct = 100 if not eligibility else 45
    score = weighted_score({"skills": skill_pct, "projects": project_pct, "resume": resume_pct,
                            "experience": experience_pct,
                            "role": role_pct, "location": location_pct, "eligibility": eligibility_pct})
    project_names = [p["name"] for p in relevant_projects[:3]]
    reason = (f"{len(matching)} matching documented skill(s), {len(project_names)} relevant verified project(s), "
              f"role categories: {', '.join(categories) or 'unclear'}. {experience_reason}")
    if resume and resume.get("review_required"):
        reason += " Resume review required: this PDF had no extractable skills."
    if not job_skills:
        reason += " Listing did not expose structured skill requirements."
    return MatchResult(score=score, experience_match=experience_pct, matching_skills=matching + matched_preferred,
                       missing_skills=missing, missing_preferred_skills=missing_preferred,
                       projects=project_names, best_resume=resume.get("path", "") if resume else "",
                       location_compatibility="preferred" if location_pct >= 70 else "review",
                       eligibility_concerns=eligibility, reason=reason)
