"""Survey pool: well-known (highly cited) arXiv papers for the onboarding rating survey.

The archive covers only the last months, so almost nothing in it is widely known yet and users end up
rating papers they have never seen. We add the most-cited arXiv papers per field (OpenAlex) as the
survey pool (`papers.in_survey=1`) and store citation counts for every arXiv paper (`papers.citations`).
The recommender then picks, within each active-learning stratum, among the most-cited candidates.
"""
from __future__ import annotations

import logging

from . import db, embed, labels, maps
from .sources import arxiv, citations

log = logging.getLogger(__name__)


def update_citations() -> int:
    """Refresh citation counts of all arXiv papers. Papers OpenAlex doesn't return by arXiv DOI keep their
    count (survey-pool papers are often merged with their journal version and were counted via
    top_cited()); papers without any count get 0."""
    ids = [r[0] for r in db.get().execute("SELECT source_id FROM papers WHERE source='arxiv'")]
    cnt = citations.counts_for(ids)
    with db.tx() as c:
        c.executemany("UPDATE papers SET citations=MAX(?, COALESCE(citations, 0)) WHERE id=?",  # primary key
                      [(cnt[i.lower()], f"arxiv:{i}") for i in ids if i.lower() in cnt])
        c.execute("UPDATE papers SET citations=0 WHERE citations IS NULL")
    log.info("citations: %d/%d papers found in OpenAlex", len(cnt), len(ids))
    return len(cnt)


def build_pool(label: bool = True) -> dict:
    top = citations.top_cited()
    cites = dict(top)
    known = {r[0] for r in db.get().execute("SELECT source_id FROM papers WHERE source='arxiv'")}
    missing = [a for a, _ in top if a not in known]
    log.info("survey pool: %d top-cited papers, %d to fetch from arXiv", len(top), len(missing))
    fetched = arxiv.by_ids(missing) if missing else []
    db.upsert_papers(fetched)
    with db.tx() as c:
        c.executemany("UPDATE papers SET in_survey=1, citations=? WHERE id=?", [(n, f"arxiv:{a}") for a, n in top])
    n_pool = db.get().execute("SELECT COUNT(*) FROM papers WHERE in_survey=1").fetchone()[0]
    n_emb = embed.embed_missing()
    n_lab = labels.label_missing() if label else 0
    n_map = maps.place_new()
    res = {"top_cited": len(top), "fetched": len(fetched), "pool": n_pool, "embedded": n_emb,
           "labelled": n_lab, "placed": n_map}
    log.info("survey pool: %s", res)
    return res
