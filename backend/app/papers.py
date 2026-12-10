"""Imported-paper registry: arXiv IDs or uploaded PDFs that are not in the static catalogue.

The frontend catalogue (src/data/papers.json) is owned by the discovery feed and is never
modified here. Imported papers live only in the backend DB and source cache
(DATA/papers/<id>/), with provenance recorded in source_meta.json.
"""

import json
from pipeline.stages import ingest as ingest_mod
from . import db, service


def _cache_root():
    return service.DATA / "papers"


def catalogue_ids():
    return {p["id"] for p in json.loads(service.PAPERS.read_text())}


def get(paper_id):
    return next((p for p in db.documents("papers") if p["id"] == paper_id), None)


def known(paper_id):
    return paper_id in catalogue_ids() or get(paper_id) is not None


def listing():
    return sorted(db.documents("papers"), key=lambda p: p.get("fetchedAt") or "", reverse=True)


def _record(paper, meta):
    """Same field names as the frontend Paper type, plus provenance; nothing is invented."""
    return {
        "id": paper.paper_id,
        "title": paper.title,
        "authors": paper.authors,
        "abstract": paper.abstract,
        "date": meta.get("date"),
        "topics": ["Imported"],
        "url": meta.get("url"),
        "pdfUrl": meta.get("pdfUrl"),
        "preview": None,
        "source": meta.get("source"),
        "sourceKind": paper.source_kind,
        "pages": meta.get("pages"),
        "fetchedAt": meta.get("fetchedAt"),
        "provenance": {k: meta[k] for k in ("sha256", "titleSource", "abstractSource") if k in meta},
        "imported": True,
    }


def import_arxiv(raw_id: str):
    arxiv_id = ingest_mod.normalize_arxiv_id(raw_id)
    base = arxiv_id.split("v")[0]
    if base in catalogue_ids():
        # Already in the shared catalogue; nothing to register, generation works directly.
        return {"id": base, "imported": False, "catalogue": True}
    cache = _cache_root() / base
    paper = ingest_mod.ingest(arxiv_id, cache)
    record = _record(paper, ingest_mod.source_meta(cache))
    db.store("papers", record["id"], record)
    return record


def import_pdf(pdf: bytes, *, source_url: str, title: str | None = None):
    paper = ingest_mod.ingest_pdf(pdf, _cache_root(), source_url=source_url, title=title)
    record = _record(paper, ingest_mod.source_meta(_cache_root() / paper.paper_id))
    db.store("papers", record["id"], record)
    return record
