from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import pytest

import database
from database import connect, insert_job, now_iso, upsert_company
from discovery.company_discovery import official_domain
from discovery.deduplication import deduplicate
from discovery.job_classifier import classify_title, is_relevant
from enrichment.company_inference import infer_company, public_suffix_domain
from enrichment.domain_extractor import domain_from_email, domain_from_url
from enrichment.email_validator import validate_email
from matching.job_matcher import match_job
from matching.ranking import weighted_score
from matching.resume_matcher import select_resume
from matching.resume_parser import ResumeParser
from models import Job
from outreach.email_generator import generate_email
from outreach.personalization import choose_projects

def test_email_validation_syntax_only():
    assert validate_email("Recruiter+Intern@Example.com")
    assert not validate_email("broken@@example.com")
    assert not validate_email("")

def test_domain_extraction():
    assert domain_from_url("https://jobs.company.co.in/role/1") == "company.co.in"
    assert domain_from_email("person@sub.example.com") == "example.com"
    assert public_suffix_domain("www.acme.co.uk") == "acme.co.uk"

def test_company_inference():
    got = infer_company("https://careers.example.com/job/1", "Data Analyst Intern - Acme Labs", "data tools")
    assert got["domain"] == "example.com"
    assert got["name"] == "Acme Labs"
    assert infer_company("https://careers.example.com/job/1", "Senior Data Scientist")["name"] == ""

def test_company_discovery_does_not_turn_job_titles_into_company_names():
    from discovery.company_discovery import CompanyDiscovery
    class Search:
        def search_many(self, _queries, per_query=10):
            yield "fixture", [
                {"title": "Software Engineer Internship", "href": "https://example.com/careers"},
                {"title": "Software Jobs - Example Labs", "href": "https://example.com/about/careers"},
            ]
    companies = CompanyDiscovery(Search()).discover(limit=2)
    assert [company["name"] for company in companies] == ["Example Labs"]

def test_company_classifier_keeps_unknown_distinct_from_non_technology():
    from enrichment.company_classifier import classify_company
    assert classify_company("Acme").get("technology_related") is None
    assert classify_company("Acme Software", domain="acme.example")["technology_related"] is True

def test_company_filtering():
    assert official_domain("https://www.example.com/careers") == "example.com"
    assert official_domain("https://www.linkedin.com/jobs/view/3") == ""
    assert official_domain("https://boards.greenhouse.io/acme") == ""
    assert official_domain("https://acme.myworkdayjobs.com/jobs") == ""

def test_contact_discovery_requires_a_resolved_public_source_url():
    from enrichment.contact_finder import public_contact_candidates
    class Search:
        def search(self, *_args, **_kwargs):
            return [{"href": "/go/v1/contact", "title": "Recruiter contact",
                     "body": "recruiter@acme.example"}]
        def resolve_result_url(self, href, _query):
            return "https://acme.example/team" if href.startswith("/") else ""
    result = public_contact_candidates("Acme", "acme.example", Search())
    assert len(result) == 1
    assert result[0]["source_url"] == "https://acme.example/team"
    class Unresolved(Search):
        def resolve_result_url(self, _href, _query): return ""
    assert public_contact_candidates("Acme", "acme.example", Unresolved()) == []

def test_classify_job_title_and_reject_irrelevant():
    assert "data_analytics" in classify_title("Data Analyst Intern")
    assert "ai_ml" in classify_title("Machine Learning Engineer Intern")
    assert classify_title("Human Resources Intern") == []
    assert not is_relevant("HR Intern", "Human Resources")
    assert classify_title("Business Analyst Intern", "Maintains client records") == []
    assert "data_analytics" in classify_title("Business Analyst Intern", "Builds SQL dashboards")

def test_all_configured_role_titles_classify_into_their_category():
    from config import load_taxonomy
    checked = 0
    for category, spec in load_taxonomy()["categories"].items():
        for title in spec.get("roles", []):
            assert category in classify_title(title, "Technical internship using Python and APIs."), title
            checked += 1
    assert checked >= 108

def test_internship_filter_uses_word_boundaries():
    assert not is_relevant("AI Engineer", "Build tools for internet-scale payment systems.")
    assert not is_relevant("Software Engineer", "The team works on internal developer tools.")
    assert is_relevant("AI Engineer Intern", "Build machine learning tools.")
    boilerplate = "<p>Note: if you are an intern, please do not apply using this link and visit separate postings.</p>"
    assert not is_relevant("Backend/API Engineer", boilerplate)
    assert is_relevant("Software Engineer", "The internship role will build internal tools.")

def test_deduplication_by_url_and_near_title():
    records = [
        {"title": "Python Developer Intern", "company": "Acme", "location": "Pune", "url": "https://a.test/job?utm_source=x"},
        {"title": "Python Developer Intern", "company": "Acme", "location": "Pune", "url": "https://a.test/job/"},
        {"title": "Python Developer Intern", "company": "Acme", "location": "Pune", "url": "https://a.test/job-copy"},
    ]
    assert len(deduplicate(records)) == 1

def test_resume_parser_missing_report(tmp_path):
    result = ResumeParser(tmp_path).scan()
    assert not result["resumes"]
    assert len(result["report"]["missing"]) == 10
    assert "ai_ml" in result["report"]["coverage_gaps"]

def test_resume_scan_extracts_skills(tmp_path, monkeypatch):
    from matching import resume_parser
    (tmp_path / "resume_ai_ml.pdf").write_bytes(b"fixture")
    monkeypatch.setattr(resume_parser, "extract_pdf_text", lambda path: "Python PyTorch and machine learning")
    result = ResumeParser(tmp_path).scan()
    assert result["resumes"][0]["skills"] == ["Python", "PyTorch"]

def test_resume_parser_extracts_text_from_a_real_pdf(tmp_path):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    path = tmp_path / "resume_ai_ml.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 72 720 Td (Python PyTorch machine learning) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    with path.open("wb") as output:
        writer.write(output)

    result = ResumeParser(tmp_path).scan()
    assert "Python PyTorch machine learning" in result["resumes"][0]["text"]
    assert {"Python", "PyTorch"}.issubset(result["resumes"][0]["skills"])
    assert (tmp_path / "exports" / "missing_resumes.json").exists()

def test_resume_selection_prefers_category_and_overlap():
    resumes = [
        {"filename": "analytics.pdf", "path": "a", "category": "data_analytics", "skills": ["SQL"]},
        {"filename": "ml.pdf", "path": "m", "category": "ai_ml", "skills": ["Python", "PyTorch"]},
    ]
    selected = select_resume(["ai_ml"], ["Python", "PyTorch"], resumes)
    assert selected["path"] == "m"
    assert select_resume([], [], []) is None
    assert select_resume(["cybersecurity"], ["Packet Tracer"], resumes) is None

def test_resume_without_extractable_skills_is_marked_for_review():
    selected = select_resume(["ai_ml"], ["Python"], [
        {"path": "opaque.pdf", "category": "ai_ml", "skills": []}])
    assert selected["path"] == "opaque.pdf"
    assert selected["review_required"] is True

def test_resume_upload_is_pdf_validated_and_saved_without_overwrite(tmp_path):
    from matching.resume_parser import save_uploaded_resume, ResumeParser
    first = save_uploaded_resume("my resume.pdf", b"%PDF-1.4\nfixture", "software", tmp_path)
    second = save_uploaded_resume("my resume.pdf", b"%PDF-1.4\nfixture", "software", tmp_path)
    assert first == second and first.is_file()
    assert ResumeParser(tmp_path).scan()["resumes"][0]["category"] == "software"
    with pytest.raises(ValueError, match="valid PDF"):
        save_uploaded_resume("resume.pdf", b"not a pdf", "software", tmp_path)
    with pytest.raises(ValueError, match="role category"):
        save_uploaded_resume("resume.pdf", b"%PDF-1.4", "unknown", tmp_path)

def test_weighted_score_bounds_and_calculation():
    from config import MATCH_WEIGHTS
    assert weighted_score({k: 100 for k in MATCH_WEIGHTS}) == 100
    assert 0 <= weighted_score({"skills": -5, "projects": 50}) <= 100

def test_job_matcher_scores_and_exposes_missing_skills():
    job = {"title": "Machine Learning Intern", "description": "Python, PyTorch, Kubernetes",
           "categories": ["ai_ml"], "required_skills": ["Python", "PyTorch", "Kubernetes"],
           "preferred_skills": [], "location": "Pune"}
    profile = {"skills": ["Python", "PyTorch"], "preferred_locations": ["Pune"]}
    projects = [{"name": "ModelBench", "categories": ["ai_ml"], "skills": ["Python"],
                 "technologies": ["scikit-learn"], "verification_status": "VERIFIED"}]
    resumes = [{"path": "ml.pdf", "category": "ai_ml", "skills": ["Python", "PyTorch"]}]
    result = match_job(job, resumes, profile, projects)
    assert result.score > 0
    assert result.matching_skills == ["Python", "PyTorch"]
    assert result.missing_skills == ["Kubernetes"]
    assert result.projects == ["ModelBench"]

def test_job_matching_uses_resume_skills_and_explicit_experience_evidence():
    result = match_job({"title": "Python Backend Intern", "description": "Requires 1 year of experience.",
                        "experience": "1 year", "categories": ["backend"],
                        "required_skills": ["Python"], "location": "Remote India"},
                       resumes=[{"path": "resume.pdf", "category": "backend", "skills": ["Python"],
                                 "text": "2 years of backend development experience."}],
                       profile={"skills": [], "preferred_locations": []}, projects=[])
    assert result.matching_skills == ["Python"]
    assert result.experience_match == 100
    assert "explicitly states 2 year(s)" in result.reason

def test_preferred_skill_gaps_are_separate_and_lightly_weighted():
    job = {"title": "Software Intern", "description": "", "categories": ["software"],
           "required_skills": ["Python"], "preferred_skills": ["Docker"], "location": "Pune"}
    profile = {"skills": ["Python"], "preferred_locations": ["Pune"]}
    result = match_job(job, [], profile, [])
    assert result.missing_skills == []
    assert result.missing_preferred_skills == ["Docker"]
    assert result.matching_skills == ["Python"]

def test_unverified_projects_do_not_match():
    result = match_job({"title": "TODO intern", "description": "", "categories": ["software"],
                        "required_skills": [], "location": ""},
                       projects=[{"name": "Unverified", "categories": ["software"], "skills": [],
                                  "technologies": [], "verification_status": "UNVERIFIED"}],
                       profile={"skills": [], "preferred_locations": []}, resumes=[])
    assert result.projects == []

def test_email_generation_uses_verified_links_and_projects():
    job = {"title": "AI Engineer Intern", "company": "Example", "url": "https://jobs.example/1",
           "source_url": "https://jobs.example/1", "categories": ["ai_ml"],
           "required_skills": ["Python", "Ollama"]}
    profile = {"full_name": "Shubham Meghani", "email": "shubham@example.com",
               "location": "Pune, Maharashtra, India", "signature_title": "Applicant",
               "github": {"url": "https://github.com/damnsunnyy", "verified": True},
               "portfolio": {"url": "https://portfolio.example", "verified": True},
               "linkedin": {"url": "https://linkedin.example", "verified": False}}
    projects = [{"name": "Echo", "description": "Local voice assistant.", "categories": ["ai_ml"],
                 "skills": ["Python", "Ollama"], "technologies": ["Python"],
                 "verification_status": "VERIFIED"}]
    draft = generate_email(job, {"email": "person@example.com"}, profile=profile, projects=projects)
    assert "AI Engineer Intern" in draft["subject"]
    assert "Echo" in draft["body"]
    assert "LinkedIn:" not in draft["body"]
    assert "https://github.com/damnsunnyy" in draft["body"]
    assert "I can share a suitable resume on request." in draft["body"]
    assert "I have attached" not in draft["body"]
    assert 50 <= draft["word_count"] <= 120

def test_email_resume_sentence_matches_attachment_state():
    job = {"title": "Software Engineer Intern", "company": "Example", "categories": ["software"]}
    contact = {"email": "person@example.com"}
    profile = {"full_name": "Shubham Meghani", "email": "shubham@example.com"}
    without_resume = generate_email(job, contact, profile=profile)
    with_resume = generate_email({**job, "resume_path": "resume_software_development.pdf"},
                                 contact, profile=profile)
    assert "I can share a suitable resume on request." in without_resume["body"]
    assert "I have attached the most relevant resume for your review." in with_resume["body"]

def test_personalization_excludes_unverified_projects():
    assert all(p["verification_status"] == "VERIFIED" for p in choose_projects(["software"]))

def test_database_persistence_and_job_deduplication(local_db):
    job = Job(title="Python Developer Intern", company="Acme", url="https://acme.test/job?utm_campaign=x",
              application_url="https://acme.test/apply", categories=["software"], status="DISCOVERED")
    job_id, created = insert_job(job)
    again, created_again = insert_job(Job(title=job.title, company=job.company, url="https://acme.test/job/",
                                          categories=["software"]))
    assert created and not created_again and again == job_id
    database.initialize()
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT application_url FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "https://acme.test/apply"

def test_database_deduplicates_normalized_title_company_location_across_urls(local_db):
    first_id, created = insert_job(Job(title="Python Developer Intern", company="Acme Labs",
        url="https://jobs.example/role-a", location="Pune, India", categories=["software"]))
    duplicate_id, duplicate_created = insert_job(Job(title=" PYTHON developer intern ", company="ACME LABS",
        url="https://jobs.example/role-b", location="pune india", categories=["software"]))
    assert created is True
    assert duplicate_created is False
    assert duplicate_id == first_id
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 1

def test_search_engine_caches_successful_results(local_db, monkeypatch):
    from discovery.search_engine import SearchEngine
    engine = SearchEngine(delay=0)
    calls = []
    monkeypatch.setattr(engine, "_perform_search",
                        lambda query, limit: calls.append((query, limit)) or [{"title": "Cached"}])
    assert engine.search("Python internship", limit=3) == [{"title": "Cached"}]
    assert engine.search(" python   internship ", limit=3) == [{"title": "Cached"}]
    assert calls == [("Python internship", 3)]

def test_search_engine_short_caches_provider_failures(local_db, monkeypatch):
    from discovery.search_engine import SearchEngine
    engine = SearchEngine(delay=0)
    calls = []
    def fail(query, limit):
        calls.append((query, limit))
        raise RuntimeError("offline provider")
    monkeypatch.setattr(engine, "_perform_search", fail)
    assert engine.search("Cloud internship", limit=2) == []
    assert engine.search("Cloud internship", limit=2) == []
    assert calls == [("Cloud internship", 2)]

def test_search_engine_uses_bounded_free_search_backends(monkeypatch):
    import sys
    import types
    from config import SEARCH_BACKENDS
    from discovery.search_engine import SearchEngine
    calls = []
    class FakeDDGS:
        def __init__(self, timeout):
            calls.append(("timeout", timeout))
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def text(self, query, **kwargs):
            calls.append((query, kwargs))
            return [{"title": "Fixture"}]
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    assert SearchEngine(timeout=7)._perform_search("Python internship", 4) == [{"title": "Fixture"}]
    assert calls == [("timeout", 7),
                     ("Python internship", {"max_results": 4, "backend": "bing"})]

def test_search_engine_falls_back_per_provider_without_discarding_results(monkeypatch):
    import sys
    import types
    from discovery.search_engine import SearchEngine
    backends = []
    class FakeDDGS:
        def __init__(self, timeout): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def text(self, query, **kwargs):
            backend = kwargs["backend"]
            backends.append(backend)
            if backend == "bing":
                raise RuntimeError("provider blocked")
            if backend == "duckduckgo":
                return [{"title": "Fallback listing"}]
            raise AssertionError("search should stop at the first provider with results")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    engine = SearchEngine(delay=0)
    assert engine._perform_search("Python internship", 3) == [{"title": "Fallback listing"}]
    assert backends == ["bing", "duckduckgo"]

def test_search_engine_ignores_malformed_provider_items_and_uses_fallback(monkeypatch):
    import sys
    import types
    from discovery.search_engine import SearchEngine
    class FakeDDGS:
        def __init__(self, timeout): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def text(self, query, **kwargs):
            if kwargs["backend"] == "bing":
                return [None, "not a result object"]
            if kwargs["backend"] == "duckduckgo":
                return [{"title": "Usable fallback"}]
            raise AssertionError("unexpected backend")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    engine = SearchEngine(delay=0)
    assert engine._perform_search("software internship", 2) == [{"title": "Usable fallback"}]
    assert engine.last_provider_status["bing"]["status"] == "empty"

def test_search_provider_health_records_real_fallback_results(local_db, monkeypatch):
    import sys
    import types
    from discovery.search_engine import SearchEngine
    class FakeDDGS:
        def __init__(self, timeout): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def text(self, query, **kwargs):
            if kwargs["backend"] == "bing":
                raise RuntimeError("blocked")
            if kwargs["backend"] == "duckduckgo":
                return [{"title": "Public listing"}]
            raise AssertionError("unexpected backend")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    assert SearchEngine(delay=0).search("AI internship", 2) == [{"title": "Public listing"}]
    health = SearchEngine.provider_health_snapshot()
    assert health["bing"]["status"] == "error"
    assert health["duckduckgo"]["status"] == "ok"

def test_brave_cloaked_search_links_resolve_without_following_redirects(local_db, monkeypatch):
    from discovery.search_engine import SearchEngine
    from discovery.job_extractor import search_result_to_job
    calls = []
    class Response:
        headers = {"Location": "https://boards.greenhouse.io/acme/jobs/123"}
    def head(url, **kwargs):
        calls.append((url, kwargs))
        return Response()
    monkeypatch.setattr("discovery.search_engine.requests.head", head)
    engine = SearchEngine(delay=0)
    result = search_result_to_job({"title": "Software Engineer Intern at Acme", "href": "/go/v1/token",
                                   "body": "Python internship"}, "software internship Pune",
                                  resolve_url=engine.resolve_result_url)
    assert result.url == "https://boards.greenhouse.io/acme/jobs/123"
    assert calls[0][0] == "https://search.brave.com/go/v1/token"
    assert calls[0][1]["allow_redirects"] is False
    assert "software+internship+Pune" in calls[0][1]["headers"]["Referer"]

def test_search_result_rejects_aggregator_and_unresolved_relative_urls():
    from discovery.job_extractor import search_result_to_job
    assert search_result_to_job({"title": "250 Software Intern Jobs in Pune | Indeed",
                                 "href": "https://in.indeed.com/jobs?q=software+intern"}, "software") is None
    assert search_result_to_job({"title": "Software Engineer Intern at Acme",
                                 "href": "/go/v1/token"}, "software") is None

def test_jobicy_feed_maps_public_internship_with_source_attribution(local_db, monkeypatch):
    from discovery.jobicy_search import JobicySearch
    class Response:
        def raise_for_status(self): pass
        def json(self):
            return {"success": True, "jobs": [{"id": 42, "jobTitle": "Data Analyst Intern",
                "companyName": "Example Analytics", "url": "https://jobicy.com/jobs/example-analyst-intern",
                "jobGeo": "APAC", "jobType": ["Internship"],
                "jobDescription": "<p>Use Python and SQL for data analysis.</p>",
                "pubDate": "2026-12-13T00:00:00Z"}]}
    calls = []
    monkeypatch.setattr("discovery.jobicy_search.requests.get",
                        lambda url, **kwargs: calls.append((url, kwargs)) or Response())
    jobs = JobicySearch(timeout=7).fetch()
    assert len(jobs) == 1
    assert jobs[0].source_name == "Jobicy public feed"
    assert jobs[0].source_url == "https://jobicy.com/jobs/example-analyst-intern"
    assert jobs[0].categories == ["data_analytics"]
    assert calls[0][1]["params"] == {"count": 100, "geo": "apac", "type": "internship"}

def test_jobicy_retry_honors_retry_after(local_db, monkeypatch):
    import requests
    from discovery.jobicy_search import JobicySearch
    calls, waits = [], []
    class Response:
        def __init__(self, status):
            self.status_code = status
            self.headers = {"Retry-After": "3"}
        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(response=self)
    monkeypatch.setattr("discovery.jobicy_search.requests.get",
                        lambda *args, **kwargs: calls.append(1) or Response(429 if len(calls) == 1 else 200))
    monkeypatch.setattr("discovery.jobicy_search.time.sleep", waits.append)
    response = JobicySearch()._get({"count": 1})
    assert response.status_code == 200
    assert len(calls) == 2 and waits == [3.0]

def test_jobicy_invalid_feed_rows_fail_softly(local_db, monkeypatch):
    from discovery.jobicy_search import JobicySearch
    class Response:
        def json(self): return {"success": True, "jobs": [None, "invalid"]}
    monkeypatch.setattr(JobicySearch, "_get", lambda *_args, **_kwargs: Response())
    assert JobicySearch().fetch() == []

def test_career_page_scraper_needs_structured_job_posting_evidence(monkeypatch):
    from discovery.career_page_scraper import CareerPageScraper
    scraper = CareerPageScraper(delay=0)
    monkeypatch.setattr(scraper, "fetch", lambda *_: (200, "<html><title>Acme Careers</title></html>"))
    assert scraper.inspect_job("https://acme.example/careers") is None
    html = '''<html><script type="application/ld+json">{"@type":"JobPosting",
    "title":"Software Engineer Intern","hiringOrganization":{"name":"Acme"},
    "description":"Python internship"}</script></html>'''
    monkeypatch.setattr(scraper, "fetch", lambda *_: (200, html))
    assert scraper.inspect_job("https://acme.example/jobs/1").status == "VERIFIED"

def test_career_fetch_records_pending_and_closed_http_statuses(monkeypatch):
    from discovery.career_page_scraper import CareerPageScraper
    scraper = CareerPageScraper(delay=0)
    monkeypatch.setattr(scraper, "_allowed", lambda _url: True)
    monkeypatch.setattr(scraper, "_public_url", lambda _url: True)
    class Response:
        def __init__(self, status):
            self.status_code = status
            self.text = "ignored"
        def raise_for_status(self): pass
    statuses = iter([202, 410])
    monkeypatch.setattr(scraper.session, "get", lambda *args, **kwargs: Response(next(statuses)))
    assert scraper.fetch("https://acme.example/jobs/1") == (202, "")
    assert scraper.last_status == 202
    assert scraper.fetch("https://acme.example/jobs/1") == (410, "")
    assert scraper.last_status == 410

def test_career_scraper_blocks_private_redirect_targets(monkeypatch):
    from discovery.career_page_scraper import CareerPageScraper
    scraper = CareerPageScraper(delay=0)
    requested = []
    monkeypatch.setattr(scraper, "_allowed", lambda _url: True)
    monkeypatch.setattr(scraper, "_public_url", lambda url: "127.0.0.1" not in url)
    class Redirect:
        status_code = 302
        headers = {"Location": "http://127.0.0.1/admin"}
    monkeypatch.setattr(scraper.session, "get", lambda url, **kwargs: requested.append(url) or Redirect())
    assert scraper.fetch("https://public.example/jobs/1") == (0, "")
    assert requested == ["https://public.example/jobs/1"]

def test_company_persistence(local_db):
    with connect() as db:
        company_id = upsert_company(db, "Acme")
    with connect() as db:
        assert db.execute("SELECT name FROM companies WHERE id=?", (company_id,)).fetchone()["name"] == "Acme"

def _approved_draft(company="Acme", email="person@example.com", status="APPROVED"):
    initial_status = "AWAITING_APPROVAL" if status == "APPROVED" else status
    with connect() as db:
        company_id = upsert_company(db, company)
        job = Job("Python Intern", company, f"https://{company.lower()}.example/job",
                  categories=["software"], status="VERIFIED")
        job_id, _ = insert_job(job, db)
        contact = db.execute("""INSERT INTO contacts(company_id,company,email,normalized_email,source_url,
            verification_status,discovered_at) VALUES(?,?,?,?,?,?,?)""",
            (company_id, company, email, email.casefold(), "https://example.com/team",
             "VERIFIED", now_iso())).lastrowid
        draft_id = db.execute("""INSERT INTO email_drafts(job_id,company_id,contact_id,recipient,subject,body,
            status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (job_id, company_id, contact, email, "Subject", "Body", initial_status, now_iso(), now_iso())).lastrowid
    if status == "APPROVED":
        from mailer.approval_manager import approve_draft
        approve_draft(draft_id)
    return draft_id, company_id, job_id, contact

def _weekday_work_time():
    return datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

def _claim_test_draft(draft_id):
    with connect() as db:
        row = dict(db.execute("SELECT * FROM email_drafts WHERE id=?", (draft_id,)).fetchone())
        db.execute("UPDATE email_drafts SET status='SENDING' WHERE id=?", (draft_id,))
    row["status"] = "SENDING"
    return row

def test_approval_enforcement(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, *_ = _approved_draft(status="AWAITING_APPROVAL")
    with pytest.raises(SafetyError, match="individually approved"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_send_reservation_is_atomic_and_single_flight(local_db, monkeypatch):
    from mailer.safety_checks import SafetyError, reserve_send
    import mailer.safety_checks as safety
    first_id, *_ = _approved_draft("Acme", "person@example.com")
    second_id, *_ = _approved_draft("Other Co", "other@example.com")
    future = _weekday_work_time()
    monkeypatch.setattr(safety, "_local_time", lambda now=None: future)
    monkeypatch.setattr(safety, "now_iso", lambda: future.astimezone(ZoneInfo("UTC")).isoformat())
    reserve_send(first_id, future)
    with pytest.raises(SafetyError, match="currently being sent"):
        reserve_send(second_id, future)
    with connect() as db:
        assert db.execute("SELECT status FROM email_drafts WHERE id=?", (first_id,)).fetchone()[0] == "SENDING"
        assert db.execute("SELECT status FROM email_drafts WHERE id=?", (second_id,)).fetchone()[0] == "APPROVED"

def test_approval_manager_updates_only_pending_draft(local_db):
    from mailer.approval_manager import approve_draft
    draft_id, *_ = _approved_draft(status="AWAITING_APPROVAL")
    approve_draft(draft_id)
    with connect() as db:
        assert db.execute("SELECT status FROM email_drafts WHERE id=?", (draft_id,)).fetchone()[0] == "APPROVED"
    with pytest.raises(ValueError):
        approve_draft(draft_id)

def test_editing_approved_content_requires_reapproval(local_db):
    from mailer.approval_manager import approve_draft, save_draft_edits
    draft_id, *_ = _approved_draft(status="AWAITING_APPROVAL")
    approve_draft(draft_id)
    save_draft_edits(draft_id, "Changed subject", "Changed body")
    with connect() as db:
        row = db.execute("SELECT status,approved_fingerprint FROM email_drafts WHERE id=?", (draft_id,)).fetchone()
    assert row["status"] == "AWAITING_APPROVAL"
    assert row["approved_fingerprint"] is None

def test_tampered_approved_content_is_blocked(local_db):
    from mailer.approval_manager import approve_draft
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, *_ = _approved_draft(status="AWAITING_APPROVAL")
    approve_draft(draft_id)
    with connect() as db:
        db.execute("UPDATE email_drafts SET body='Changed after approval' WHERE id=?", (draft_id,))
    with pytest.raises(SafetyError, match="changed"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_expired_approval_requires_a_fresh_individual_review(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, *_ = _approved_draft()
    with connect() as db:
        db.execute("UPDATE email_drafts SET approved_at='2020-01-01T00:00:00+00:00' WHERE id=?", (draft_id,))
    with pytest.raises(SafetyError, match="approval expired"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_approved_email_for_closed_job_is_blocked(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, _, job_id, _ = _approved_draft()
    with connect() as db:
        db.execute("UPDATE jobs SET status='CLOSED' WHERE id=?", (job_id,))
    with pytest.raises(SafetyError, match="no longer an active opportunity"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_daily_cap_enforcement(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    database.set_state("daily_email_cap", "1")
    draft_id, company_id, *_ = _approved_draft()
    with connect() as db:
        db.execute("INSERT INTO email_events(recipient,event_type,created_at) VALUES(?,?,?)",
                   ("elsewhere@example.net", "SENT", "2026-12-14T03:00:00+00:00"))
    with pytest.raises(SafetyError, match="Daily email cap"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_duplicate_recipient_and_company_suppression(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, *_ = _approved_draft()
    with connect() as db:
        db.execute("INSERT INTO email_events(draft_id,recipient,event_type,created_at) VALUES(?,?,?,?)",
                   (draft_id, "person@example.com", "SENT", now_iso()))
    with pytest.raises(SafetyError, match="already received"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_company_level_contact_suppression(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    first_id, _, _, _ = _approved_draft("Acme", "person@example.com")
    second_id, _, _, _ = _approved_draft("Acme", "other@example.com")
    with connect() as db:
        db.execute("INSERT INTO email_events(draft_id,recipient,event_type,created_at) VALUES(?,?,?,?)",
                   (first_id, "person@example.com", "SENT", now_iso()))
    with pytest.raises(SafetyError, match="company"):
        check_send_allowed(second_id, _weekday_work_time())

def test_recipient_must_match_verified_contact(local_db):
    from mailer.approval_manager import approve_draft
    from mailer.safety_checks import SafetyError, check_send_allowed
    draft_id, *_ = _approved_draft()
    with connect() as db:
        db.execute("UPDATE email_drafts SET status='AWAITING_APPROVAL',approved_at=NULL,"
                   "approved_fingerprint=NULL,recipient='different@example.com' WHERE id=?", (draft_id,))
    approve_draft(draft_id)
    with pytest.raises(SafetyError, match="verified contact address"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_opt_out_enforcement(local_db):
    from mailer.safety_checks import SafetyError, check_send_allowed
    from mailer.unsubscribe_manager import unsubscribe, is_suppressed
    draft_id, *_ = _approved_draft()
    unsubscribe("person@example.com")
    assert is_suppressed("person@example.com")
    with pytest.raises(SafetyError, match="opt-out"):
        check_send_allowed(draft_id, _weekday_work_time())

def test_bounce_is_tracked_and_suppressed(local_db):
    from mailer.event_manager import record_bounce
    from mailer.unsubscribe_manager import is_suppressed
    draft_id, *_ = _approved_draft()
    record_bounce(draft_id, "fixture bounce")
    assert is_suppressed("person@example.com")
    with connect() as db:
        assert db.execute("SELECT status FROM email_drafts WHERE id=?", (draft_id,)).fetchone()[0] == "FAILED"
        assert db.execute("SELECT event_type FROM email_events WHERE draft_id=?", (draft_id,)).fetchone()[0] == "BOUNCED"

def test_contact_duplicate_prevention(local_db):
    from pipeline import add_contact
    add_contact("Acme", "Recruiter@Example.com", source_url="https://example.com/team")
    with pytest.raises(ValueError, match="already"):
        add_contact("Other", "recruiter@example.com", source_url="https://other.example/team")

def test_contact_verification_requires_public_url(local_db):
    from mailer.approval_manager import mark_contact_verified
    draft_id, _, _, contact_id = _approved_draft(status="AWAITING_APPROVAL")
    with pytest.raises(ValueError):
        mark_contact_verified(contact_id, "file:///private")

def test_smtp_failure_is_recorded_without_retry(local_db, monkeypatch):
    import mailer.smtp_client as smtp
    draft_id, *_ = _approved_draft()
    monkeypatch.setattr(smtp, "check_send_allowed", lambda _id: {
        "recipient": "person@example.com", "subject": "Subject", "body": "Body", "resume_path": ""})
    monkeypatch.setattr(smtp, "reserve_send", lambda _id: _claim_test_draft(draft_id))
    monkeypatch.setattr(smtp, "secret", lambda name: "safe" if name == "GMAIL_ADDRESS" else "not-a-real-secret")
    class FailingSMTP:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, _message): raise smtp.smtplib.SMTPRecipientsRefused({})
    monkeypatch.setattr(smtp.smtplib, "SMTP", FailingSMTP)
    with pytest.raises(smtp.MailSendError):
        smtp.send_approved(draft_id)
    with connect() as db:
        assert db.execute("SELECT event_type FROM email_events WHERE draft_id=?", (draft_id,)).fetchone()[0] == "FAILED"

def test_mocked_smtp_success_is_tracked_as_sent(local_db, monkeypatch):
    import mailer.smtp_client as smtp
    draft_id, _, job_id, _ = _approved_draft()
    monkeypatch.setattr(smtp, "check_send_allowed", lambda _id: {
        "job_id": job_id, "recipient": "person@example.com", "subject": "Subject", "body": "Body", "resume_path": ""})
    monkeypatch.setattr(smtp, "reserve_send", lambda _id: _claim_test_draft(draft_id))
    monkeypatch.setattr(smtp, "secret", lambda name: "safe" if name == "GMAIL_ADDRESS" else "not-a-real-secret")
    class AcceptingSMTP:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, _message): return {}
    monkeypatch.setattr(smtp.smtplib, "SMTP", AcceptingSMTP)
    result = smtp.send_approved(draft_id)
    assert result["draft_id"] == draft_id
    with connect() as db:
        assert db.execute("SELECT status FROM email_drafts WHERE id=?", (draft_id,)).fetchone()[0] == "SENT"
        assert db.execute("SELECT status FROM applications WHERE job_id=?", (job_id,)).fetchone()[0] == "SENT"

def test_permanent_smtp_rejection_invalidates_and_suppresses_contact(local_db, monkeypatch):
    import mailer.smtp_client as smtp
    from mailer.unsubscribe_manager import is_suppressed
    draft_id, *_ = _approved_draft()
    monkeypatch.setattr(smtp, "check_send_allowed", lambda _id: {
        "recipient": "person@example.com", "subject": "Subject", "body": "Body", "resume_path": ""})
    monkeypatch.setattr(smtp, "reserve_send", lambda _id: _claim_test_draft(draft_id))
    monkeypatch.setattr(smtp, "secret", lambda name: "safe" if name == "GMAIL_ADDRESS" else "not-a-real-secret")
    class RefusedSMTP:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, _message):
            raise smtp.smtplib.SMTPRecipientsRefused({"person@example.com": (550, b"fixture")})
    monkeypatch.setattr(smtp.smtplib, "SMTP", RefusedSMTP)
    with pytest.raises(smtp.MailSendError, match="permanent"):
        smtp.send_approved(draft_id)
    assert is_suppressed("person@example.com")
    with connect() as db:
        contact = db.execute("SELECT status,verification_status FROM contacts").fetchone()
    assert tuple(contact) == ("INVALID", "INVALID")

def test_send_gate_never_reaches_smtp_without_approval(local_db, monkeypatch):
    import mailer.smtp_client as smtp
    from mailer.safety_checks import SafetyError
    draft_id, *_ = _approved_draft(status="AWAITING_APPROVAL")
    called = []
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda *a, **k: called.append(True))
    with pytest.raises(SafetyError):
        smtp.send_approved(draft_id)
    assert not called

def test_business_scheduler_skips_weekend_and_closes(local_db):
    from mailer.safety_checks import next_business_time
    friday_evening = datetime(2026, 12, 18, 18, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert next_business_time(friday_evening).weekday() == 0
    assert next_business_time(friday_evening).hour == 9

def test_search_queries_expand_categories():
    from discovery.job_board_search import build_queries
    q = build_queries("ai_ml", "India", max_queries=20)
    assert q and any("Machine Learning" in x for x in q)
    with pytest.raises(ValueError):
        build_queries("not-a-role")

def test_search_query_builder_includes_titles_added_to_taxonomy(monkeypatch):
    from config import load_taxonomy
    import discovery.job_board_search as search
    taxonomy = load_taxonomy()
    taxonomy["categories"]["software"]["roles"].append("Custom Quantum Runtime Intern")
    monkeypatch.setattr(search, "load_taxonomy", lambda: taxonomy)
    queries = search.build_queries("software", "India", max_queries=100)
    assert any("Custom Quantum Runtime Intern" in query for query in queries)

def test_all_role_queries_cover_each_category():
    from discovery.job_board_search import build_queries
    from config import load_taxonomy
    categories = set(load_taxonomy()["categories"])
    queries = build_queries(all_roles=True, max_queries=45)
    assert len(queries) == 45
    assert len(queries) > 0
    assert any("boards.greenhouse.io" in query for query in queries)
    # Round-robin term groups keep every role family represented under the default query budget.
    terms = {
        "data_analytics": "Data Analyst",
        "ai_ml": "AI Engineer",
        "data_science": "Data Science",
        "data_engineering": "Data Engineer",
        "software": "Software Engineer",
        "full_stack": "Full Stack",
        "backend": "Backend Developer",
        "cloud_devops": "Cloud Engineer",
        "cybersecurity": "Cybersecurity",
        "emerging": "Robotics Software",
        "technical_product": "Technical Product",
    }
    for category in categories:
        assert any(terms[category] in query for query in queries), category

def test_ats_connectors_parse_public_board_urls():
    from discovery.ats_job_search import PublicATSSearch
    ats = PublicATSSearch()
    greenhouse, lever = ats.handles_from_urls([
        "https://boards.greenhouse.io/acme/jobs/123",
        "https://jobs.lever.co/example/abc"])
    assert greenhouse == {"acme"}
    assert lever == {"example"}
    retry = ats.session.get_adapter("https://").max_retries
    assert retry.respect_retry_after_header is True
    assert 429 in retry.status_forcelist

def test_greenhouse_public_feed_confirms_live_listing_and_caches_board(local_db, monkeypatch):
    from discovery.ats_job_search import PublicATSSearch
    class Response:
        status_code = 200
        def json(self):
            return {"jobs": [{"id": 123, "title": "Software Engineer Intern",
                              "absolute_url": "https://boards.greenhouse.io/acme/jobs/123",
                              "content": "Python internship", "location": {"name": "Remote"}}]}
    calls = []
    ats = PublicATSSearch()
    monkeypatch.setattr(ats, "_get", lambda url, **kwargs: calls.append(url) or Response())
    checked, job = ats.inspect_url("https://boards.greenhouse.io/acme/jobs/123")
    assert checked is True
    assert job.title == "Software Engineer Intern"
    assert job.status == "VERIFIED"
    assert job.company == "Unknown company"
    assert job.application_url == "https://boards.greenhouse.io/acme/jobs/123"
    checked, missing = ats.inspect_url("https://boards.greenhouse.io/acme/jobs/999")
    assert checked is True and missing is None
    assert calls == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs"]

def test_lever_eu_feed_parses_application_link_and_preserves_region(local_db, monkeypatch):
    from discovery.ats_job_search import PublicATSSearch
    class Response:
        status_code = 200
        def json(self):
            return [{"id": "abc-123", "text": "Python Backend Intern",
                     "hostedUrl": "https://jobs.eu.lever.co/acme/abc-123",
                     "applyUrl": "https://jobs.eu.lever.co/acme/abc-123/apply",
                     "description": "<p>Backend internship</p>", "descriptionPlain": "Backend internship",
                     "categories": {"location": "Remote", "commitment": "Internship"}}]
    calls = []
    ats = PublicATSSearch()
    monkeypatch.setattr(ats, "_get", lambda url, **kwargs: calls.append(url) or Response())
    checked, job = ats.inspect_url("https://jobs.eu.lever.co/acme/abc-123")
    assert checked and job.status == "VERIFIED"
    assert job.company == "Unknown company"
    assert job.application_url.endswith("/apply")
    assert job.work_mode == ""
    assert calls == ["https://api.eu.lever.co/v0/postings/acme"]

def test_greenhouse_invalid_feed_is_unavailable_not_a_closed_job(monkeypatch):
    from discovery.ats_job_search import PublicATSSearch
    class Response:
        status_code = 200
        def json(self): return {"unexpected": "shape"}
    ats = PublicATSSearch()
    monkeypatch.setattr(ats, "_get", lambda *_args, **_kwargs: Response())
    checked, job = ats.inspect_url("https://boards.greenhouse.io/acme/jobs/123")
    assert checked is False and job is None

def test_jsonld_job_extraction():
    from discovery.job_extractor import parse_job_page
    html = '''<html><script type="application/ld+json">{"@type":"https://schema.org/JobPosting","title":"AI Engineer Intern",
    "hiringOrganization":{"name":"Acme"},"description":"Python internship","skills":"Python; PyTorch",
    "potentialAction":{"@type":"ApplyAction","target":{"urlTemplate":"https://apply.acme.example/jobs/1"}},
    "jobLocation":{"address":{"addressLocality":"Pune","addressCountry":"India"}}}</script></html>'''
    job = parse_job_page(html, "https://acme.example/jobs/1")
    assert job.company == "Acme"
    assert job.location == "Pune, India"
    assert job.required_skills == ["Python", "PyTorch"]
    assert job.application_url == "https://apply.acme.example/jobs/1"
    assert job.status == "VERIFIED"

def test_search_result_drops_generic_job_category_pages_and_does_not_infer_company_from_host():
    from discovery.job_extractor import search_result_to_job
    assert search_result_to_job({"title": "Software Intern", "href": "https://example.com/careers/jobs",
                                 "body": "Apply now"}, "software internship") is None
    job = search_result_to_job({"title": "Software Engineer Intern", "href": "https://example.com/job/123",
                                "body": "Python internship"}, "software internship")
    assert job.company == "Unknown company"

def test_application_tracker_persistence(local_db):
    from tracking.application_tracker import update_application
    job_id, *_ = _approved_draft()
    update_application(job_id, "INTERVIEW", "fixture")
    with connect() as db:
        assert db.execute("SELECT status FROM applications WHERE job_id=?", (job_id,)).fetchone()[0] == "INTERVIEW"

def test_pipeline_restart_does_not_lose_job(local_db):
    job_id, *_ = _approved_draft()
    database.initialize()
    with connect() as db:
        assert db.execute("SELECT id FROM jobs WHERE id=?", (job_id,)).fetchone()

def test_export_and_report(local_db, tmp_path, monkeypatch):
    from pipeline import export_jobs
    from tracking.reports import morning_report
    import config
    monkeypatch.setattr(config, "EXPORTS_DIR", tmp_path)
    monkeypatch.setattr("pipeline.EXPORTS_DIR", tmp_path)
    job_id, *_ = _approved_draft()
    path = export_jobs("csv")
    assert path.exists()
    report = morning_report()
    assert "Internship preparation report" in report

def test_invalid_application_status(local_db):
    from tracking.application_tracker import update_application
    with pytest.raises(ValueError):
        update_application(1, "MADE_UP")

def test_database_backup(local_db):
    backup = database.backup(local_db)
    assert backup.exists()
    with connect(backup) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == database.SCHEMA_VERSION

def test_database_migrates_previous_match_schema(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE job_matches(id INTEGER PRIMARY KEY, job_id INTEGER UNIQUE, score REAL NOT NULL, "
                    "matching_skills TEXT, missing_skills TEXT, projects TEXT, best_resume TEXT, "
                    "location_compatibility TEXT, eligibility_concerns TEXT, reason TEXT, matched_at TEXT)")
    monkeypatch.setattr(database, "DB_PATH", path)
    database.initialize(path)
    with database.connect(path) as migrated:
        columns = {row["name"] for row in migrated.execute("PRAGMA table_info(job_matches)")}
        assert "missing_preferred_skills" in columns
        assert "experience_match" in columns
        assert "application_url" in {row["name"] for row in migrated.execute("PRAGMA table_info(jobs)")}

def test_database_restores_new_columns_on_existing_workspace(local_db):
    with connect() as db:
        db.execute("ALTER TABLE jobs DROP COLUMN application_url")
        db.execute("ALTER TABLE job_matches DROP COLUMN experience_match")
    database.initialize(local_db)
    with connect() as db:
        assert "application_url" in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        assert "experience_match" in {row["name"] for row in db.execute("PRAGMA table_info(job_matches)")}

def test_pipeline_match_persists_weighted_results(local_db, monkeypatch):
    import pipeline
    pipeline.seed_reference_data()
    job_id, _ = insert_job(Job(title="AI Engineer Intern", company="Acme",
        url="https://acme.example/role", description="Python and Ollama", categories=["ai_ml"],
        required_skills=["Python", "Ollama"], preferred_skills=["Kubernetes"], status="DISCOVERED"))
    monkeypatch.setattr(pipeline, "scan_resumes", lambda: {"resumes": [], "report": {"coverage_gaps": []}})
    result = pipeline.run_matching()
    assert result["jobs_matched"] == 1
    with connect() as db:
        row = db.execute("SELECT score,missing_preferred_skills FROM job_matches WHERE job_id=?", (job_id,)).fetchone()
    assert row["score"] > 0
    assert json.loads(row["missing_preferred_skills"]) == ["Kubernetes"]

def test_matching_and_stats_exclude_skipped_aggregator_jobs(local_db, monkeypatch):
    import pipeline
    from tracking.analytics import overview
    pipeline.seed_reference_data()
    skipped_id, _ = insert_job(Job(title="Software Engineer Intern", company="Indeed",
        url="https://in.indeed.com/jobs?q=software", categories=["software"], status="SKIPPED"))
    live_id, _ = insert_job(Job(title="Software Engineer Intern", company="Acme",
        url="https://acme.example/jobs/intern", categories=["software"], status="DISCOVERED"))
    with connect() as db:
        db.execute("INSERT INTO job_matches(job_id,score,matched_at) VALUES(?,?,?)",
                   (skipped_id, 50, now_iso()))
    monkeypatch.setattr(pipeline, "scan_resumes", lambda: {"resumes": [], "report": {"coverage_gaps": []}})
    result = pipeline.run_matching()
    assert result["jobs_matched"] == 1
    stats = overview()
    assert stats["relevant_jobs"] == 1
    assert stats["matched_jobs"] == 1
    with connect() as db:
        assert db.execute("SELECT 1 FROM job_matches WHERE job_id=?", (live_id,)).fetchone()
        assert db.execute("SELECT 1 FROM job_matches WHERE job_id=?", (skipped_id,)).fetchone() is None

def test_offline_pipeline_discovers_verifies_matches_and_stores_a_draft(local_db, monkeypatch):
    from types import SimpleNamespace
    import pipeline
    from outreach import email_generator
    monkeypatch.setattr(email_generator, "load_profile", lambda: {
        "full_name": "Test Applicant", "email": "applicant@example.com",
        "signature_title": "Technology Internship Applicant",
        "github": {"url": "https://github.com/test-applicant", "verified": True},
        "portfolio": {"url": "https://portfolio.example", "verified": True},
    })

    class OfflineSearch:
        def search_many(self, queries):
            for query in queries:
                stamp = now_iso()
                with connect() as db:
                    db.execute("INSERT OR REPLACE INTO search_cache(query_key,query_text,result_json,fetched_at,expires_at) "
                               "VALUES(?,?,?,?,?)",
                               (query, query, "{}", stamp, stamp))
                yield query, [{"title": "Software Engineer Intern - Example Labs",
                               "href": "https://jobs.example.test/engineering-intern",
                               "body": "Software internship using Python and REST APIs."}]

    class OfflineATS:
        def fetch(self, _urls): return []

    class OfflineJobicy:
        def fetch(self): return []

    class OfflineCareerPage:
        def inspect_job(self, url, source_url=""):
            return Job(title="Software Engineer Intern", company="Example Labs", url=url,
                       source_url=source_url or url, location="Pune, India",
                       description="Software internship using Python and REST APIs.",
                       required_skills=["Python", "REST APIs"], categories=["software"], status="VERIFIED")

    monkeypatch.setattr(pipeline, "PublicATSSearch", OfflineATS)
    monkeypatch.setattr(pipeline, "JobicySearch", OfflineJobicy)
    monkeypatch.setattr(pipeline, "CareerPageScraper", OfflineCareerPage)
    monkeypatch.setattr(pipeline, "scan_resumes", lambda: {"resumes": [], "report": {"coverage_gaps": []}})
    pipeline.seed_reference_data()
    found = pipeline.discover_jobs(role="software", location="India", max_queries=2,
                                   searcher=SimpleNamespace(engine=OfflineSearch()))
    assert found["added"] == 1
    with connect() as db:
        history = db.execute("SELECT source,detail FROM search_history LIMIT 1").fetchone()
        history_count = db.execute("SELECT COUNT(*) FROM search_history").fetchone()[0]
    assert history["source"] == "DDGS"
    assert "startpage" in history["detail"]
    assert history_count == 3
    with connect() as db:
        assert db.execute("SELECT 1 FROM search_history WHERE source='Jobicy public API'").fetchone()
    pipeline.add_contact("Example Labs", "recruiter@example.com", "Alex Example", "Recruiter",
                         "https://example.com/team")

    result = pipeline.generate_drafts(limit=5)
    assert result["drafts_created"] == 1
    with connect() as db:
        job = db.execute("SELECT status FROM jobs").fetchone()
        draft = db.execute("SELECT * FROM email_drafts").fetchone()
    assert job["status"] == "DRAFTED"
    assert draft["status"] == "AWAITING_APPROVAL"
    assert "https://github.com/test-applicant" in draft["body"]
    assert "https://portfolio.example" in draft["body"]

def test_pipeline_and_schedule_once_cli_dispatch_to_offline_runner(local_db, monkeypatch, capsys):
    import main
    calls = []
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "run_pipeline", lambda: calls.append("pipeline") or {"offline": True})
    assert main.main(["pipeline"]) == 0
    assert main.main(["schedule", "--once"]) == 0
    assert calls == ["pipeline", "pipeline"]
    assert capsys.readouterr().out.count('"offline": true') == 2

def test_contact_discovery_explains_when_public_evidence_is_missing(local_db, monkeypatch):
    import pipeline
    with connect() as db:
        upsert_company(db, "Acme", "acme.example", "https://acme.example")
        upsert_company(db, "Unknown Domain Co")
    class EmptySearch:
        def search(self, *_args, **_kwargs): return []
    monkeypatch.setattr("discovery.search_engine.SearchEngine", lambda: EmptySearch())
    result = pipeline.find_contacts()
    reasons = {row["company"]: row["reason"] for row in result["company_results"]}
    assert "No explicitly published" in reasons["Acme"]
    assert "No employer domain" in reasons["Unknown Domain Co"]
    assert result["contacts_added"] == 0

def test_pipeline_failure_is_persisted_for_dashboard_diagnostics(local_db, monkeypatch):
    import pipeline
    monkeypatch.setattr(pipeline, "discover_jobs", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable")))
    with pytest.raises(RuntimeError, match="provider unavailable"):
        pipeline.run_pipeline()
    assert database.get_state("pipeline_status") == "FAILED"
    assert "RuntimeError" in database.get_state("pipeline_last_error")

def test_dashboard_starts_with_empty_workspace_and_review_workflows(local_db):
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "dashboard" / "app.py",
                            default_timeout=20).run()
    assert not app.exception
    assert {tab.label for tab in app.tabs} >= {"Jobs", "Resumes", "Contacts", "Email drafts",
                                               "Pipeline & provider health"}

def test_global_pause_blocks_processing(local_db, monkeypatch, tmp_path):
    import pipeline
    pause_file = tmp_path / "PAUSED"
    monkeypatch.setattr(pipeline, "GLOBAL_PAUSE_FILE", pause_file)
    pipeline.ensure_processing_allowed()
    pause_file.write_text("paused", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Processing is paused"):
        pipeline.ensure_processing_allowed()
    pause_file.unlink()
    database.set_state("paused", "1")
    with pytest.raises(RuntimeError, match="Processing is paused"):
        pipeline.ensure_processing_allowed()

def test_draft_generation_limits_one_contact_per_company(local_db, monkeypatch):
    import pipeline
    from pipeline import generate_drafts
    from config import load_profile
    company_id = None
    job_ids = []
    with connect() as db:
        company_id = upsert_company(db, "Acme")
        for index in (1, 2):
            job_id, _ = insert_job(Job(title=f"Software Engineer Intern {index}", company="Acme",
                url=f"https://acme.example/role-{index}", categories=["software"],
                required_skills=["Python"], status="MATCHED"), db)
            db.execute("""INSERT INTO job_matches(job_id,score,matching_skills,missing_skills,projects,best_resume,
                location_compatibility,eligibility_concerns,reason,matched_at)
                VALUES(?, ?, '[]','[]','[]','', 'preferred','[]','fixture',?)""", (job_id, 90-index, now_iso()))
            job_ids.append(job_id)
        db.execute("""INSERT INTO contacts(company_id,company,name,email,normalized_email,title,source_url,
            verification_status,discovered_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (company_id, "Acme", "Alex Example", "alex@example.com", "alex@example.com", "Recruiter",
             "https://acme.example/team", "PUBLICLY_LISTED_UNVERIFIED", now_iso()))
    monkeypatch.setattr(pipeline, "verify_job", lambda _job_id, **_kwargs: True)
    monkeypatch.setattr(pipeline, "run_matching", lambda: {})
    result = generate_drafts()
    assert result["drafts_created"] == 1
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM email_drafts").fetchone()[0] == 1

def test_draft_generation_excludes_listings_that_fail_fresh_recheck(local_db, monkeypatch):
    import pipeline
    job_id, _ = insert_job(Job(title="Software Engineer Intern", company="Acme",
        url="https://acme.example/role", categories=["software"], status="MATCHED"))
    with connect() as db:
        company_id = db.execute("SELECT company_id FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
        db.execute("""INSERT INTO job_matches(job_id,score,matching_skills,missing_skills,projects,best_resume,
            location_compatibility,eligibility_concerns,reason,matched_at)
            VALUES(?,90,'[]','[]','[]','','preferred','[]','fixture',?)""", (job_id, now_iso()))
        db.execute("""INSERT INTO contacts(company_id,company,email,normalized_email,source_url,
            verification_status,discovered_at) VALUES(?,?,?,?,?,?,?)""",
            (company_id, "Acme", "recruiter@acme.example", "recruiter@acme.example",
             "https://acme.example/team", "PUBLICLY_LISTED_UNVERIFIED", now_iso()))
    monkeypatch.setattr(pipeline, "verify_job", lambda _job_id, **_kwargs: False)
    result = pipeline.generate_drafts()
    assert result["drafts_created"] == 0
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM email_drafts").fetchone()[0] == 0

def test_failed_job_recheck_resets_stale_matched_status(local_db, monkeypatch):
    from pipeline import verify_job
    job_id, _ = insert_job(Job(title="Python Developer Intern", company="Acme",
        url="https://acme.example/role", categories=["software"], status="MATCHED"))
    class OfflineScraper:
        def inspect_job(self, *_args): return None
    monkeypatch.setattr("pipeline.CareerPageScraper", lambda: OfflineScraper())
    assert verify_job(job_id) is False
    with connect() as db:
        assert db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "DISCOVERED"

def test_closed_job_page_is_not_verified(local_db, monkeypatch):
    from pipeline import verify_job
    from models import Job as JobRecord
    job_id, _ = insert_job(Job(title="Python Developer Intern", company="Acme",
        url="https://acme.example/role", categories=["software"], status="MATCHED"))
    closed = JobRecord(title="Python Developer Intern", company="Acme", url="https://acme.example/role",
        description="Python internship. This job is no longer accepting applications.",
        categories=["software"], status="VERIFIED")
    class ClosedScraper:
        def inspect_job(self, *_args): return closed
    monkeypatch.setattr("pipeline.CareerPageScraper", lambda: ClosedScraper())
    assert verify_job(job_id) is False
    with connect() as db:
        assert db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "CLOSED"

def test_proactive_draft_requires_verified_company_and_no_verified_job(local_db):
    from pipeline import generate_proactive_drafts
    with connect() as db:
        company_id = upsert_company(db, "Acme Software")
        db.execute("""UPDATE companies SET website='https://acme.example',careers_url='https://acme.example/careers',
            description='Builds software products for data teams.',sector='Software',technology_related=1,status='VERIFIED'
            WHERE id=?""", (company_id,))
        db.execute("""INSERT INTO contacts(company_id,company,name,email,normalized_email,title,source_url,
            verification_status,discovered_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (company_id, "Acme Software", "Alex Example", "alex@acme.example", "alex@acme.example",
             "Engineering Manager", "https://acme.example/team", "PUBLICLY_LISTED_UNVERIFIED", now_iso()))
    result = generate_proactive_drafts()
    assert result["proactive_drafts_created"] == 1
    with connect() as db:
        draft = db.execute("SELECT subject,body,status,job_id FROM email_drafts").fetchone()
    assert draft["status"] == "AWAITING_APPROVAL"
    assert draft["job_id"] is None
    assert "current or upcoming" in draft["body"]
