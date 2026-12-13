"""Optional local Ollama helper. No remote AI service is used."""
from __future__ import annotations
import requests
from config import OLLAMA_MODEL, OLLAMA_URL, REQUEST_TIMEOUT

def summarize_job(text: str, model: str = OLLAMA_MODEL, timeout: int = REQUEST_TIMEOUT) -> str:
    if not text.strip():
        return ""
    response = requests.post(f"{OLLAMA_URL.rstrip('/')}/api/generate",
        json={"model": model, "prompt": "Summarize this job description in three factual bullets. Do not add details.\n\n" + text[:12000],
              "stream": False}, timeout=timeout)
    response.raise_for_status()
    return str(response.json().get("response", "")).strip()
