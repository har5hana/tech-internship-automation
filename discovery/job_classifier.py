from __future__ import annotations
import html
import re
from config import EXCLUDED_ROLE_TERMS, load_taxonomy

def _contains_phrase(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(phrase.casefold()) + r"(?![a-z0-9])",
                          (text or "").casefold()))

def classify_title(title: str, description: str = "") -> list[str]:
    title_norm = re.sub(r"[^a-z0-9+#. ]", " ", title.lower())
    plain_description = html.unescape(re.sub(r"<[^>]*>", " ", (description or "")[:2000]))
    combined = f"{title} {plain_description}".lower()
    if any(term in title_norm for term in EXCLUDED_ROLE_TERMS):
        return []
    categories = []
    for key, item in load_taxonomy().get("categories", {}).items():
        hits = [term for term in item.get("keywords", []) if _contains_phrase(title_norm, term)]
        if hits:
            categories.append(key)
    broad_analyst_titles = ("business analyst", "operations analyst", "product analyst")
    technical_evidence = ("sql", "python", "power bi", "tableau", "excel", "database", "dashboard",
                          "data analytics", "data analysis", "reporting", "technical", "programming",
                          "business intelligence", "statistics", "lookml", "looker")
    if (any(_contains_phrase(title_norm, term) for term in broad_analyst_titles)
            and not any(_contains_phrase(combined, term) for term in technical_evidence)):
        return []
    # Technical description may establish a category when title is generic intern/engineering.
    if not categories and any(_contains_phrase(title_norm, term) for term in
                              ("engineering intern", "technology intern", "internship", "intern")):
        for key, item in load_taxonomy().get("categories", {}).items():
            if any(_contains_phrase(combined, term) for term in item.get("keywords", [])[:12]):
                categories.append(key)
    return list(dict.fromkeys(categories))

def is_internship_like(title: str, description: str = "") -> bool:
    title_text = (title or "").casefold()
    terms = load_taxonomy().get("internship_terms", [])
    if any(_contains_phrase(title_text, term) for term in terms):
        return True

    # Some ATS listings have a generic title but clearly describe a trainee role.
    # Decode and flatten HTML first so tags/entities do not affect phrase checks.
    description_text = re.sub(r"<[^>]*>", " ", html.unescape((description or "")[:1500])).casefold()
    if not any(_contains_phrase(description_text, term) for term in terms):
        return False

    # Employer pages sometimes put a blanket warning on professional openings:
    # "if you are an intern ... do not apply; visit our separate postings".
    # A mention of interns in such a warning must not make this role eligible.
    sentences = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", description_text))
    exclusion_terms = ("do not apply", "don't apply", "not applicable", "not for interns",
                       "not for internship applicants")
    for sentence in sentences:
        has_intern_term = any(_contains_phrase(sentence, term) for term in terms)
        if has_intern_term and any(phrase in sentence for phrase in exclusion_terms):
            return False
    return True

def is_relevant(title: str, description: str = "") -> bool:
    return bool(classify_title(title, description)) and is_internship_like(title, description)
