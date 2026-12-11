"""Continuous archive growth: keep adding older arXiv papers while the APIs allow it.

`python -m scholar_rec grow` runs forever (or until SR_GROW_MAX_PAPERS is reached):

  1. walk backwards one submission day at a time from the day before the oldest archive paper
     (cursor stored in kv `grow_cursor`), fetching every paper submitted that day in the AI-related
     categories (GROW_CATEGORIES, incl. cross-lists);
  2. after ~`batch` new papers: embed (GTE) → label (Qwen via vLLM) → place on the Scholar Map;
  3. fetch OpenAlex citation counts for the new papers while the free daily budget allows
     (read from OpenAlex's x-ratelimit-remaining; SR_OPENALEX_RESERVE_GROW requests are left for the daily
     highly-cited-author lookup);
  4. back off when the APIs refuse (arXiv 429/503, OpenAlex 429) and pause around the daily digest run
     (weekdays 09:30–12:00 KST) so the live pipeline gets the arXiv quota first.

New papers become archive papers (in_archive=1): they are candidates for the rating survey, random
negatives and score calibration, and appear on the map.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone

from . import collect, db, embed, labels, maps
from .sources import arxiv, citations

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
# AI-centred growth (AI/ML/DL, CV, NLP, robotics, RL, speech, IR, medical imaging / biomedical AI); papers
# cross-listed in any of these count. One day of arXiv: ~55 % of all submissions (767 of 1,390 on 2026-05-27).
# The daily digest still collects every category. Override with SR_GROW_CATEGORIES (comma separated, "" = all).
AI_CATEGORIES = ["cs.AI", "cs.LG", "cs.CV", "cs.CL", "cs.RO", "cs.NE", "cs.IR", "cs.MA", "cs.SD", "cs.HC",
                 "cs.GR", "stat.ML", "eess.IV", "eess.AS", "eess.SP", "eess.SY", "q-bio.QM", "physics.med-ph"]
_env = os.environ.get("SR_GROW_CATEGORIES")
GROW_CATEGORIES = AI_CATEGORIES if _env is None else [c.strip() for c in _env.split(",") if c.strip()]


def _cursor() -> date:
    c = db.kv_get("grow_cursor")
    if c:
        return date.fromisoformat(c)
    oldest = db.get().execute("SELECT MIN(substr(published,1,10)) FROM papers WHERE in_archive=1").fetchone()[0]
    return date.fromisoformat(oldest) - timedelta(days=1)


def _quiet_hours() -> bool:
    now = datetime.now(KST)
    return collect.is_digest_day(now.date()) and (9, 30) <= (now.hour, now.minute) < (12, 0)


def _openalex_budget() -> int:
    """Requests grow may spend: keep SR_OPENALEX_RESERVE_GROW (default 400) for the daily notable-author lookup."""
    return citations.budget_left() - int(os.environ.get("SR_OPENALEX_RESERVE_GROW", 400))


def fetch_day(d: date) -> int:
    papers = []
    for p in arxiv.submitted_between(d, d, categories=GROW_CATEGORIES or None):
        p["in_archive"] = True
        papers.append(p)
    n = db.upsert_papers(papers)
    log.info("grow: %s → %d papers (%d new)", d, len(papers), n)
    return n


def process(new_ids: list[str]) -> None:
    embed.embed_missing()
    labels.label_missing()
    maps.place_new()
    maps.invalidate()
    if new_ids and _openalex_budget() > 0:
        src = [i.split(":", 1)[1] for i in new_ids if i.startswith("arxiv:")]
        src = src[: max(0, _openalex_budget()) * 100]
        try:
            cnt = citations.counts_for(src)
            with db.tx() as c:
                c.executemany("UPDATE papers SET citations=MAX(?, COALESCE(citations,0)) WHERE id=?",
                              [(cnt.get(a.lower(), 0), f"arxiv:{a}") for a in src])
        except Exception as e:
            log.warning("grow: citations skipped (%s)", e)


def run(batch: int = 5000, max_papers: int | None = None, stop_before: date = date(2015, 1, 1),
        fetch_only: bool = False) -> None:
    """fetch_only: store the papers only (no embedding, LLM labels, map placement or citations, no GPU);
    run `embed`, `label`, `fit-map`/daily run and `citations` later to process them."""
    max_papers = max_papers or int(os.environ.get("SR_GROW_MAX_PAPERS", 400000))
    def handle(new_ids: list[str]) -> None:
        if fetch_only:
            log.info("grow: fetch-only, %d new papers stored unprocessed", len(new_ids))
        else:
            process(new_ids)
    pending: list[str] = []
    while True:
        n_total = db.get().execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        if n_total >= max_papers:
            log.info("grow: reached %d papers (SR_GROW_MAX_PAPERS) — stopping", n_total)
            break
        if _quiet_hours():
            if pending:
                handle(pending)
                pending = []
            time.sleep(600)
            continue
        d = _cursor()
        if d < stop_before:
            log.info("grow: reached %s — stopping", stop_before)
            break
        before = {r[0] for r in db.get().execute(
            "SELECT id FROM papers WHERE substr(published,1,10)=?", (d.isoformat(),))}
        try:
            fetch_day(d)
        except Exception as e:  # arXiv refuses for now: wait and retry the same day
            log.warning("grow: arXiv failed for %s (%s); retrying in 15 min", d, e)
            time.sleep(900)
            continue
        after = [r[0] for r in db.get().execute(
            "SELECT id FROM papers WHERE substr(published,1,10)=?", (d.isoformat(),))]
        pending += [i for i in after if i not in before]
        db.kv_set("grow_cursor", (d - timedelta(days=1)).isoformat())
        if len(pending) >= batch:
            handle(pending)
            pending = []
    if pending:
        handle(pending)
