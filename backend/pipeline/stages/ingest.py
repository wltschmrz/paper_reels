"""Bounded source ingestion (arXiv or an uploaded PDF); archive members are read, never extracted."""

import datetime, hashlib, io, json, re, tarfile
from pathlib import Path
import httpx
import pymupdf
from bs4 import BeautifulSoup
from ..contracts import PaperDoc, Section

ID = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$")
_ARXIV_FORMS = re.compile(
    r"^(?:arxiv:\s*|(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/)?"
    r"(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?/?$",
    re.I,
)
UPLOAD_ID = re.compile(r"^pdf-[0-9a-f]{12}$")
PDF_LIMIT = 40_000_000
MAX_UPLOAD_PAGES = 120


def normalize_arxiv_id(raw: str) -> str:
    """Accept a bare ID, `arXiv:ID`, or an arxiv.org abs/pdf URL; return the bare ID."""
    m = _ARXIV_FORMS.fullmatch((raw or "").strip())
    if not m:
        raise ValueError("Expected an arXiv identifier such as 2401.12345 or an arxiv.org/abs URL")
    return m.group(1)


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _write_source_meta(cache: Path, meta: dict):
    (cache / "source_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))


def source_meta(cache: Path) -> dict:
    p = cache / "source_meta.json"
    return json.loads(p.read_text()) if p.exists() else {}


def fetch(url, limit=40_000_000):
    with httpx.stream(
        "GET",
        url,
        timeout=90,
        follow_redirects=True,
        headers={"User-Agent": "ScholarShortsResearch/0.2"},
    ) as r:
        r.raise_for_status()
        body = bytearray()
        for part in r.iter_bytes():
            body.extend(part)
            if len(body) > limit:
                raise ValueError("arXiv response exceeds size limit")
        return bytes(body)


def ingest(arxiv_id, cache: Path, pdf_limit=40_000_000):
    if not ID.fullmatch(arxiv_id):
        raise ValueError("Expected arXiv identifier, not arbitrary URL")
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / "paper.json"
    if dest.exists():
        return PaperDoc.model_validate_json(dest.read_text())
    soup = BeautifulSoup(fetch(f"https://arxiv.org/abs/{arxiv_id}"), "html.parser")
    meta = lambda n: soup.find("meta", attrs={"name": n})
    title = meta("citation_title")["content"]
    abstract = soup.select_one("blockquote.abstract").get_text(" ", strip=True)
    abstract = re.sub(r"^Abstract:\s*", "", abstract)
    # Pin the fetched revision so source/PDF and shared facts cannot silently mix revisions.
    version_link = soup.find("meta", attrs={"name": "citation_pdf_url"})
    canonical = version_link["content"].rsplit("/", 1)[-1] if version_link else arxiv_id
    versions = re.findall(re.escape(arxiv_id.split("v")[0]) + r"v\d+", str(soup))
    if "v" not in canonical and versions:
        canonical = max(versions, key=lambda v: int(v.split("v")[-1]))
    if "v" in arxiv_id:
        canonical = arxiv_id
    pdf = fetch(f"https://arxiv.org/pdf/{canonical}", limit=pdf_limit)
    (cache / "paper.pdf").write_bytes(pdf)
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        sections = [
            Section(
                id=f"page-{i + 1}", title=f"Page {i + 1}", text=p.get_text(), page=i + 1
            )
            for i, p in enumerate(doc)
        ]
    kind = "pdf"
    try:
        source = fetch(f"https://arxiv.org/src/{canonical}", limit=20_000_000)
        with tarfile.open(fileobj=io.BytesIO(source), mode="r:*") as tar:
            total = 0
            for member in tar:
                if not member.isfile() or not member.name.endswith(".tex"):
                    continue
                total += member.size
                if total > 30_000_000:
                    raise ValueError("Expanded source too large")
                text = tar.extractfile(member).read().decode("utf-8", errors="replace")
                sections.append(
                    Section(id=f"latex-{len(sections)}", title=member.name, text=text)
                )
                kind = "latex"
    except (httpx.HTTPError, tarfile.TarError, ValueError):
        pass
    paper = PaperDoc(
        paper_id=arxiv_id.split("v")[0],
        arxiv_id=arxiv_id.split("v")[0],
        version=canonical,
        source_kind=kind,
        title=title,
        authors=[
            m["content"]
            for m in soup.find_all("meta", attrs={"name": "citation_author"})
        ],
        abstract=abstract,
        sections=sections,
    )
    date = meta("citation_date") or meta("citation_online_date")
    _write_source_meta(cache, {
        "source": "arXiv",
        "url": f"https://arxiv.org/abs/{canonical}",
        "pdfUrl": f"https://arxiv.org/pdf/{canonical}",
        "date": date["content"].replace("/", "-") if date else None,
        "pages": sum(1 for s in sections if s.page),
        "fetchedAt": _now(),
    })
    dest.write_text(paper.model_dump_json(indent=2))
    return paper


def _pdf_abstract(first_pages: str) -> str:
    """Abstract paragraph copied verbatim from the PDF text; empty when not clearly delimited."""
    m = re.search(
        r"\bA\s?BSTRACT\b[\s.:—-]*(.+?)(?:\n\s*(?:\d+|I)\.?\s+I\s?NTRODUCTION\b|\n\s*Keywords?\b|\n\s*\n\s*\n)",
        first_pages, re.S | re.I,
    )
    return re.sub(r"\s+", " ", m.group(1)).strip()[:4000] if m else ""


def ingest_pdf(pdf: bytes, cache_root: Path, *, source_url: str, title: str | None = None) -> PaperDoc:
    """Ingest a user-supplied PDF. Provenance (source_url) is mandatory; metadata is never invented."""
    if not re.fullmatch(r"https?://\S{4,2000}", source_url or ""):
        raise ValueError("source_url (http/https link to the original paper) is required for provenance")
    if len(pdf) > PDF_LIMIT:
        raise ValueError("PDF exceeds size limit")
    if not pdf.startswith(b"%PDF-"):
        raise ValueError("File is not a PDF")
    paper_id = "pdf-" + hashlib.sha256(pdf).hexdigest()[:12]
    cache = cache_root / paper_id
    if (cache / "paper.json").exists():
        return PaperDoc.model_validate_json((cache / "paper.json").read_text())
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf")
    except Exception as e:
        raise ValueError(f"PDF could not be parsed: {e}") from e
    with doc:
        if doc.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported")
        if doc.page_count > MAX_UPLOAD_PAGES:
            raise ValueError(f"PDF has {doc.page_count} pages; limit is {MAX_UPLOAD_PAGES}")
        sections = [
            Section(id=f"page-{i + 1}", title=f"Page {i + 1}", text=p.get_text(), page=i + 1)
            for i, p in enumerate(doc)
        ]
        pdf_title = (doc.metadata or {}).get("title", "").strip()
        pdf_author = (doc.metadata or {}).get("author", "").strip()
    if sum(len(s.text.strip()) for s in sections) < 500:
        raise ValueError("PDF has no extractable text (scanned image?); OCR is not supported")
    first_line = next((ln.strip() for ln in sections[0].text.splitlines() if len(ln.strip()) > 8), "")
    title_source = "user" if title else "pdf_metadata" if pdf_title else "first_line"
    final_title = (title or pdf_title or first_line).strip()[:300]
    if not final_title:
        raise ValueError("Could not determine a title; pass one explicitly")
    abstract = _pdf_abstract("\n".join(s.text for s in sections[:2]))
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "paper.pdf").write_bytes(pdf)
    paper = PaperDoc(
        paper_id=paper_id,
        source_kind="pdf",
        title=final_title,
        authors=[a.strip() for a in re.split(r"[;,]| and ", pdf_author) if a.strip()],
        abstract=abstract,
        sections=sections,
    )
    _write_source_meta(cache, {
        "source": "upload",
        "url": source_url,
        "pdfUrl": None,
        "date": None,
        "pages": len(sections),
        "sha256": hashlib.sha256(pdf).hexdigest(),
        "titleSource": title_source,
        "abstractSource": "pdf_text" if abstract else "not_found",
        "fetchedAt": _now(),
    })
    (cache / "paper.json").write_text(paper.model_dump_json(indent=2))
    return paper


def quote_errors(facts, paper):
    normalize = lambda s: re.sub(r"\s+", " ", s).strip()
    corpus = normalize(
        paper.abstract + "\n" + "\n".join(s.text for s in paper.sections)
    )
    errors = []
    if facts.paper_id != paper.paper_id:
        errors.append("paper_id does not match source")
    if len(facts.ids()) != len(facts.facts):
        errors.append("duplicate fact IDs")
    if not facts.facts:
        errors.append("fact sheet is empty")
    for fact in facts.facts:
        quote = normalize(fact.source.quote or "")
        if not quote or quote not in corpus:
            errors.append(f"{fact.id}: source.quote must occur verbatim in source")
    return errors
