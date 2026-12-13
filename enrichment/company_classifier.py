from __future__ import annotations
TECH_TERMS = ("software", "technology", "cloud", "data", "artificial intelligence", "machine learning",
              "cybersecurity", "developer", "engineering", "digital", "platform", "semiconductor")

def classify_company(name: str, description: str = "", domain: str = "") -> dict[str, object]:
    text = f"{name} {description} {domain}".lower()
    hits = [term for term in TECH_TERMS if term in text]
    return {"technology_related": True if hits else None, "sector": hits[0].title() if hits else "Unknown",
            "evidence_terms": hits}
