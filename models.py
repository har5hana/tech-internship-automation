"""Small typed records shared across discovery, matching, and outreach."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

@dataclass
class Job:
    title: str
    company: str
    url: str
    source_url: str = ""
    source_name: str = ""
    location: str = ""
    work_mode: str = ""
    employment_type: str = ""
    description: str = ""
    required_skills: list[str] = field(default_factory=list)
    preferred_skills: list[str] = field(default_factory=list)
    experience: str = ""
    education: str = ""
    deadline: str = ""
    posted_date: str = ""
    salary: str = ""
    application_method: str = ""
    application_url: str = ""
    categories: list[str] = field(default_factory=list)
    status: str = "DISCOVERED"
    verified_at: str = ""
    discovered_at: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

@dataclass
class Contact:
    company: str
    email: str = ""
    name: str = ""
    title: str = ""
    source_url: str = ""
    verification_status: str = "UNKNOWN"
    phone: str = ""
    discovered_at: str = ""

@dataclass
class MatchResult:
    score: float
    experience_match: float
    matching_skills: list[str]
    missing_skills: list[str]
    missing_preferred_skills: list[str]
    projects: list[str]
    best_resume: str
    location_compatibility: str
    eligibility_concerns: list[str]
    reason: str
