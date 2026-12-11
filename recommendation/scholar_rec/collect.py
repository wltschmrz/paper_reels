"""Building the paper archive and fetching daily batches."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from . import db
from .sources import arxiv

log = logging.getLogger(__name__)

# ~10k-paper archive spread over fields so the Scholar Map has structure beyond ML.
ARCHIVE_QUOTAS: dict[str, int] = {
    # computer science
    "cs.CV": 1400, "cs.LG": 1400, "cs.CL": 1000, "cs.AI": 500, "cs.RO": 400, "cs.GR": 200,
    "cs.CR": 250, "cs.HC": 200, "cs.IR": 200, "cs.SD": 150, "cs.DC": 150, "cs.NE": 100,
    # statistics / EE
    "stat.ML": 250, "stat.ME": 200, "eess.IV": 250, "eess.SP": 250, "eess.AS": 100, "eess.SY": 150,
    # mathematics
    "math.OC": 200, "math.PR": 150, "math.AP": 150, "math.NA": 150, "math.CO": 150,
    # physics & astronomy
    "quant-ph": 300, "cond-mat.mtrl-sci": 150, "cond-mat.stat-mech": 150, "hep-th": 150, "hep-ph": 150,
    "physics.flu-dyn": 100, "physics.optics": 100, "gr-qc": 100, "physics.chem-ph": 100,
    "physics.med-ph": 100, "astro-ph.GA": 150, "astro-ph.CO": 150,
    # life sciences, economics, finance
    "q-bio.NC": 100, "q-bio.QM": 100, "q-bio.BM": 100, "econ.GN": 100, "econ.EM": 50, "q-fin.ST": 100,
}

ARCHIVE_MONTHS = [(2026, m) for m in range(6, 12)]  # Jun–Nov 2026


def _month_bounds(y: int, m: int) -> tuple[date, date]:
    d0 = date(y, m, 1)
    d1 = (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)
    return d0, d1


def collect_archive(quotas: dict[str, int] | None = None, months=None, end: date | None = None) -> int:
    quotas = quotas or ARCHIVE_QUOTAS
    months = months or ARCHIVE_MONTHS
    total = 0
    for cat, q in quotas.items():
        per = max(1, round(q * 1.08 / len(months)))  # small overshoot to compensate cross-list duplicates
        for (y, m) in months:
            d0, d1 = _month_bounds(y, m)
            if end and d1 > end:
                d1 = end
            # sort by relevance inside the month window gives a spread over the month instead of only its last day
            query = f"cat:{cat} AND submittedDate:[{d0:%Y%m%d}0000 TO {d1:%Y%m%d}2359]"
            papers = list(arxiv.search(query, max_results=per, sort_by="relevance", page_size=per))
            for p in papers:
                p["in_archive"] = 1
            n = db.upsert_papers(papers)
            total += n
            log.info("archive %s %d-%02d: fetched %d, new %d (total new %d)", cat, y, m, len(papers), n, total)
    return total


# --- digest calendar -----------------------------------------------------------
# Like the arXiv mailing, a digest is produced on weekdays. Digest day D contains
# papers first submitted after the previous digest day and up to D-1 (UTC), so the
# Monday digest covers Fri+Sat+Sun submissions.

def is_digest_day(d: date) -> bool:
    return d.weekday() < 5


def previous_digest_day(d: date) -> date:
    x = d - timedelta(days=1)
    while not is_digest_day(x):
        x -= timedelta(days=1)
    return x


def submission_window(d: date) -> tuple[date, date]:
    """Submission dates [a, b] covered by the digest of day d."""
    return previous_digest_day(d), d - timedelta(days=1)


def digest_day_for_submission(s: date) -> date:
    x = s + timedelta(days=1)
    while not is_digest_day(x):
        x += timedelta(days=1)
    return x


def collect_digest_day(d: date, categories: list[str] | None = None, catch_up: int = 0) -> int:
    """Fetch every arXiv paper of the digest day's submission window (all categories by default).

    With catch_up > 0 (live daily runs) the query also covers the previous `catch_up` days: arXiv
    announces papers submitted after the 14:00 ET cut-off one day later, so papers that were not
    yet public at the previous run are picked up and assigned to today's digest.
    """
    a, b = submission_window(d)
    a = a - timedelta(days=catch_up)
    papers: dict[str, dict] = {}
    try:
        for c in (categories or [None]):
            for p in arxiv.submitted_between(a, b, category=c):
                # a paper belongs to the digest of the day it was posted on arXiv (v1 date, UTC), not the
                # day it was fetched — papers posted late in the day arrive with the next run
                p["digest_date"] = (p.get("published") or d.isoformat())[:10]
                papers[p["id"]] = p
    finally:  # keep what was fetched if the API gives up mid-way; the next (retried) run adds the rest
        if catch_up:
            known = set()
            ids = list(papers)
            for i in range(0, len(ids), 900):
                q = f"SELECT id FROM papers WHERE digest_date IS NOT NULL AND id IN ({','.join('?' * len(ids[i:i+900]))})"
                known |= {r[0] for r in db.get().execute(q, ids[i:i + 900])}
            papers = {k: v for k, v in papers.items() if k not in known}
        n = db.upsert_papers(papers.values())
        log.info("digest %s (submitted %s..%s): fetched %d, new %d", d, a, b, len(papers), n)
    return len(papers)
