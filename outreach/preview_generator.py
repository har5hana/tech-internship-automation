from pathlib import Path
from config import EXPORTS_DIR, ensure_directories

def render_preview(draft: dict, output: Path | None = None) -> str:
    text = (f"To: {draft.get('recipient', '')}\nSubject: {draft.get('subject', '')}\n"
            f"Resume: {draft.get('resume_path') or '[none selected - add a suitable PDF]'}\n\n"
            f"{draft.get('body', '')}\n\nSource links: {', '.join(draft.get('source_links', []))}\n")
    if output:
        output.write_text(text, encoding="utf-8")
    return text

def save_previews(drafts: list[dict]) -> Path:
    ensure_directories()
    output = EXPORTS_DIR / "email_previews.txt"
    output.write_text("\n\n" + ("-" * 72) + "\n\n".join(render_preview(d) for d in drafts), encoding="utf-8")
    return output
