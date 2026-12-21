"""Paper PDFs for the Q&A service: cached locally, downloaded on first use from an allowed host.

The recommendation DB holds ~726k papers, so the service cannot ship every PDF. A request may
carry the paper's PDF URL (from the recommendation DB); it is downloaded once into the papers
directory as <paper key>.pdf. Only https URLs on allowed hosts are fetched (SS_QA_PDF_HOSTS),
with a size cap and a PDF signature check, so the service cannot be used to fetch arbitrary
URLs from inside the GPU network.
"""

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,99}$")
DEFAULT_HOSTS = "arxiv.org,export.arxiv.org,openreview.net"
MAX_BYTES = int(os.getenv("SS_QA_PDF_MAX_BYTES", 64_000_000))
TIMEOUT = float(os.getenv("SS_QA_PDF_TIMEOUT_SEC", 60))
UA = "ScholarShorts-QA/0.1 (paper question answering; research prototype)"


class PaperUnavailable(Exception):
    """No cached PDF and no URL to fetch it from (HTTP 404)."""


class FetchFailed(Exception):
    """The PDF host could not be reached or refused (HTTP 502)."""


class NotAPdf(Exception):
    """The URL is not allowed or did not return a PDF (HTTP 422)."""


def allowed_hosts():
    return {h.strip().lower() for h in os.getenv("SS_QA_PDF_HOSTS", DEFAULT_HOSTS).split(",") if h.strip()}


def check_key(paper_key: str) -> str:
    if not KEY.fullmatch(paper_key or "") or ".." in paper_key:
        raise NotAPdf(f"invalid paper id {paper_key!r}")
    return paper_key


def check_url(url: str) -> str:
    u = urlparse(url or "")
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not host:
        raise NotAPdf("PDF URL must be https")
    if not any(host == h or host.endswith("." + h) for h in allowed_hosts()):
        raise NotAPdf(f"PDF host {host} is not allowed (SS_QA_PDF_HOSTS)")
    return url


def ensure_pdf(papers_dir: Path, paper_key: str, pdf_url: str | None = None) -> Path:
    """Path of the paper's PDF, downloading it if needed."""
    check_key(paper_key)
    papers_dir = Path(papers_dir)
    path = papers_dir / f"{paper_key}.pdf"
    if path.exists() and path.stat().st_size > 0:
        return path
    if not pdf_url:
        raise PaperUnavailable(f"no PDF cached for {paper_key} and no pdf_url given")
    check_url(pdf_url)
    papers_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=papers_dir, suffix=".part")
    try:
        size = 0
        with os.fdopen(fd, "wb") as out, httpx.stream("GET", pdf_url, timeout=TIMEOUT, follow_redirects=True,
                                                     headers={"User-Agent": UA}) as r:
            if r.status_code >= 400:
                raise FetchFailed(f"PDF host answered HTTP {r.status_code}")
            check_url(str(r.url))  # a redirect must stay on an allowed host
            for chunk in r.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise NotAPdf(f"PDF larger than {MAX_BYTES // 1_000_000} MB")
                out.write(chunk)
        with open(tmp, "rb") as f:
            if f.read(5) != b"%PDF-":
                raise NotAPdf("the URL did not return a PDF")
        os.replace(tmp, path)
        return path
    except httpx.TimeoutException as e:
        raise FetchFailed(f"PDF download timed out after {TIMEOUT:.0f} s") from e
    except httpx.HTTPError as e:
        raise FetchFailed(f"PDF download failed: {type(e).__name__}") from e
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
