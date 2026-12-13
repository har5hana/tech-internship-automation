from matching.resume_matcher import select_resume
from matching.resume_parser import ResumeParser

def choose_resume(categories, skills, scan_result=None):
    scan_result = scan_result or ResumeParser().scan()
    selected = select_resume(categories, skills, scan_result["resumes"])
    return selected or {"path": "", "filename": "", "category": "", "review_required": True}
