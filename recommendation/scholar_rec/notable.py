"""Highly cited authors (>= SR_NOTABLE_MIN_CITATIONS total citations, default 10k) on recommended papers.

Identity comes from OpenAlex's per-work authorship (the arXiv DOI record of the paper → author id →
the author's total `cited_by_count`), not from matching names, so two people with the same name on
different papers get different ids. Residual risk: OpenAlex itself sometimes merges different people
into one profile (seen for "Yang Song"), which can mark a junior author with a famous namesake's
count. Papers OpenAlex has not indexed yet (usually a few days after arXiv) are retried later.

Result per paper: papers.notable_authors = {"<name as in our author list>": total citations}.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta

from . import db
from .sources import citations

log = logging.getLogger(__name__)
MIN_CITATIONS = int(os.environ.get("SR_NOTABLE_MIN_CITATIONS", 10000))
RESERVE = int(os.environ.get("SR_OPENALEX_RESERVE", 0))


def _due(ids: list[str]) -> list[str]:
    """Papers never looked up, or not found in OpenAlex at least a day ago (retry)."""
    if not ids:
        return []
    retry_before = (date.today() - timedelta(days=1)).isoformat()
    due = set()
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        q = f"SELECT id, oa_authors_checked FROM papers WHERE id IN ({','.join('?' * len(part))}) AND source='arxiv'"
        for r in db.get().execute(q, part):
            chk = r["oa_authors_checked"]
            if chk is None or (chk.startswith("missing:") and chk[8:] <= retry_before):
                due.add(r["id"])
    return [i for i in dict.fromkeys(ids) if i in due]  # keep the caller's priority order


def update(paper_ids: list[str], max_requests: int | None = None) -> dict:
    """Look up authorships + author totals for the given papers (in order) within the OpenAlex budget."""
    due = _due(paper_ids)
    stats = {"papers": 0, "found": 0, "notable_papers": 0, "requests": 0}
    norm = db.norm_author
    for i in range(0, len(due), 100):
        if citations.budget_left() <= RESERVE or (max_requests is not None and stats["requests"] >= max_requests):
            break
        chunk = due[i:i + 100]
        try:
            auth = citations.work_authorships([c.split(":", 1)[1] for c in chunk])
            stats["requests"] += 1
            ids = sorted({a["author_id"] for v in auth.values() for a in v if a["author_id"]})
            known = {r[0]: r[1] for r in db.get().execute(
                f"SELECT id, cited_by_count FROM oa_authors WHERE id IN ({','.join('?' * len(ids))}) "
                "AND updated_at >= date('now', '-30 days')", ids)} if ids else {}
            missing = [a for a in ids if a not in known]
            if missing:
                got = citations.author_counts(missing)
                stats["requests"] += (len(missing) + 99) // 100
                with db.tx() as c:
                    c.executemany("INSERT OR REPLACE INTO oa_authors VALUES (?,?,?,date('now'))",
                                  [(k, n, cnt) for k, (n, cnt) in got.items()])
                known.update({k: cnt for k, (_, cnt) in got.items()})
        except citations.BudgetExhausted as e:
            log.info("notable authors: %s", e)
            break
        rows = {r["id"]: json.loads(r["authors"] or "[]") for r in db.get().execute(
            f"SELECT id, authors FROM papers WHERE id IN ({','.join('?' * len(chunk))})", chunk)}
        updates = []
        for pid in chunk:
            aid = pid.split(":", 1)[1].lower()
            if aid not in auth:
                updates.append((None, f"missing:{date.today()}", pid))
                continue
            ours = rows.get(pid, [])
            by_norm = {norm(n): n for n in ours}
            notable = {}
            for a in auth[aid]:
                cnt = known.get(a["author_id"], 0)
                if cnt < MIN_CITATIONS:
                    continue
                # map the OpenAlex authorship to the name in our (arXiv) author list: same name, else same position
                name = by_norm.get(norm(a["name"])) or (ours[a["position"]] if a["position"] < len(ours)
                                                        and len(ours) == len(auth[aid]) else None)
                if name:
                    notable[name] = cnt
            updates.append((json.dumps(notable, ensure_ascii=False) if notable else None, date.today().isoformat(), pid))
            stats["found"] += 1
            stats["notable_papers"] += bool(notable)
        with db.tx() as c:
            c.executemany("UPDATE papers SET notable_authors=?, oa_authors_checked=? WHERE id=?", updates)
        stats["papers"] += len(chunk)
    log.info("notable authors: %s (budget left %s)", stats, citations.budget_left())
    return stats


def priority_ids(days: int = 10) -> list[str]:
    """What users see first: papers with reels, latest digest days (newest first), recently read/rated."""
    c = db.get()
    ids = [r[0] for r in c.execute("SELECT DISTINCT paper_id FROM reels")]
    ids += [r[0] for r in c.execute(
        "SELECT paper_id FROM digest_items WHERE digest_date >= date('now', ?) ORDER BY digest_date DESC, rank",
        (f"-{days} days",))]
    ids += [r[0] for r in c.execute(
        "SELECT paper_id FROM reads WHERE created_at >= datetime('now','-14 days') UNION "
        "SELECT paper_id FROM ratings WHERE created_at >= datetime('now','-14 days')")]
    ids += [r[0] for r in c.execute(
        "SELECT id FROM papers WHERE digest_date >= date('now', ?) ORDER BY digest_date DESC", (f"-{days} days",))]
    return list(dict.fromkeys(ids))
