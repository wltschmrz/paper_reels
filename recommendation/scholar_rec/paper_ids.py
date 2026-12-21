"""Paper ID mapping between the recommendation DB and the backend services.

recommendation   'arxiv:2610.20674'    'openreview:AbC123'
video pipeline   '2610.20674'          'pdf-<sha256[:12]>' (uploaded PDF; see backend/app/papers.py)
QA service       '2610.20674'          'openreview-AbC123' (PDF cache key, [A-Za-z0-9._-])

arXiv IDs drop the 'arxiv:' prefix and the version, so PDFs and reels already made for the
frontend catalogue (src/data/papers.json, bare arXiv IDs) are reused.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

ARXIV_NEW = re.compile(r"^\d{4}\.\d{4,5}$")


def arxiv_id(paper_id: str) -> str | None:
    """Bare arXiv ID of a recommendation paper ID, or None for other sources."""
    if not paper_id.startswith("arxiv:"):
        return None
    return re.sub(r"v\d+$", "", paper_id.split(":", 1)[1])


def backend_key(paper_id: str) -> str:
    """Key used by the QA service's PDF cache (and the video pipeline for arXiv papers)."""
    a = arxiv_id(paper_id)
    if a:
        return a.replace("/", "_")  # old-style IDs such as hep-th/9901001
    return re.sub(r"[^A-Za-z0-9._-]", "-", paper_id.replace(":", "-", 1))[:100]


def from_backend(backend_id: str) -> str | None:
    """Recommendation ID of a video-pipeline paper ID (None for uploaded PDFs, which need a lookup).
    Storyboards may carry the 'arxiv:' prefix and a version, so both are accepted."""
    bare = re.sub(r"v\d+$", "", re.sub(r"^arxiv:", "", (backend_id or "").strip(), flags=re.I))
    if ARXIV_NEW.fullmatch(bare):
        return "arxiv:" + bare
    return None


def pdf_url(paper: dict) -> str | None:
    """The paper's PDF URL (arXiv papers always have one)."""
    url = paper.get("pdf_url")
    if url:
        return url.replace("http://", "https://", 1)
    a = arxiv_id(paper.get("id", ""))
    return f"https://arxiv.org/pdf/{a}" if a else None


def allowed_url(url: str, hosts: set[str]) -> bool:
    u = urlparse(url or "")
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in hosts)
