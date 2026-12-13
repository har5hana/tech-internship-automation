from __future__ import annotations
from .contact_finder import public_contact_candidates

def find_recruiter_contacts(company: str, domain: str, engine):
    """Find publicly listed contacts; there is deliberately no email-pattern guessing."""
    return public_contact_candidates(company, domain, engine)
