from __future__ import annotations
from config import MAX_RESULTS_PER_QUERY, MAX_SEARCH_QUERIES, load_taxonomy
from .search_engine import SearchEngine

LOCATIONS = ["Pune", "India", "Bengaluru", "Mumbai", "Remote India"]
ROLE_SEARCH_TERMS = {
    "data_analytics": ["Data Analyst", "Business Intelligence", "Product Analyst", "SQL Analyst"],
    "ai_ml": ["AI Engineer", "Machine Learning", "Generative AI", "LLM RAG", "Computer Vision"],
    "data_science": ["Data Science", "Applied Scientist", "Decision Scientist"],
    "data_engineering": ["Data Engineer", "ETL", "Data Pipeline", "Analytics Engineer"],
    "software": ["Software Engineer", "Python Developer", "Java Developer", "Backend Developer", "Frontend Developer"],
    "full_stack": ["Full Stack Developer", "React Developer", "Django Developer", "Node.js Developer"],
    "backend": ["Backend Developer", "API Developer", "Python Backend"],
    "cloud_devops": ["Cloud Engineer", "DevOps", "Site Reliability", "Kubernetes"],
    "cybersecurity": ["Cybersecurity", "Security Engineer", "SOC Analyst"],
    "emerging": ["Robotics Software", "Embedded Software", "QA Automation", "Blockchain Developer"],
    "technical_product": ["Technical Product", "Solutions Engineer", "Engineering Intern", "Developer Relations"],
}
SITES = ["Greenhouse", "Lever", "Workday", "company careers"]

def build_queries(role: str | None = None, location: str | None = None,
                  all_roles: bool = False, max_queries: int = MAX_SEARCH_QUERIES) -> list[str]:
    taxonomy = load_taxonomy().get("categories", {})
    roles = [role] if role else list(taxonomy)
    if not role and not all_roles:
        roles = ["software", "ai_ml", "data_analytics"]
    places = [location] if location else LOCATIONS
    if role and role not in taxonomy:
        raise ValueError(f"Unknown role category '{role}'. Available: {', '.join(taxonomy)}")
    if not roles:
        return []
    queries = []
    qualifiers = ["internship", "summer internship", "graduate trainee", "fresher internship"]
    # Add one role query for each category before cycling through secondary titles.
    maximum_rounds = max(1, (max_queries + len(roles) - 1) // len(roles))
    for round_index in range(maximum_rounds):
      for role_index, category in enumerate(roles):
        if category not in taxonomy:
            raise ValueError(f"Unknown role category '{category}'. Available: {', '.join(taxonomy)}")
        # Keep the hand-picked broad terms, but include titles added to the JSON
        # taxonomy too. A user can extend discovery by editing data/role_taxonomy.json.
        terms = list(dict.fromkeys(ROLE_SEARCH_TERMS.get(category, [])
                                   + taxonomy[category].get("roles", [])))
        if not terms:
            continue
        term = terms[round_index % len(terms)]
        place = places[(round_index + role_index) % len(places)]
        qualifier = qualifiers[(round_index + role_index) % len(qualifiers)]
        queries.append(f'"{term}" {qualifier} {place} technology careers')
        if round_index < 2:
            queries.append(f'site:boards.greenhouse.io "{term}" internship India')
            queries.append(f'site:jobs.lever.co "{term}" intern India')
        if len(queries) >= max_queries:
            break
      if len(queries) >= max_queries:
          break
    # stable order, bounded work, less repeat search traffic
    return list(dict.fromkeys(queries))[:max_queries]

class JobBoardSearch:
    def __init__(self, search_engine: SearchEngine | None = None):
        self.engine = search_engine or SearchEngine()

    def search(self, role: str | None = None, location: str | None = None,
               all_roles: bool = False, max_queries: int = MAX_SEARCH_QUERIES):
        from .job_extractor import search_result_to_job
        results = []
        queries = build_queries(role, location, all_roles, max_queries)
        resolve_url = getattr(self.engine, "resolve_result_url", None)
        for query, found in self.engine.search_many(queries, MAX_RESULTS_PER_QUERY):
            for item in found:
                job = search_result_to_job(item, query, resolve_url=resolve_url)
                if job:
                    results.append(job)
        return results
