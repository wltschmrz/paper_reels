"""Daily pipeline: fetch → embed → label → place on map → per-user digests → notification e-mails."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import collect, config, db, embed, labels, mailer, maps, notable, recommender, reels
from .sources import openreview

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
_run_lock = threading.Lock()


def category_path(p: dict) -> str:
    return " > ".join(x for x in (p.get("field"), p.get("subfield"), p.get("sub_subfield")) if x)


def digest_rows(d: str) -> list:
    return db.get().execute(
        "SELECT * FROM papers WHERE digest_date=? AND emb_idx IS NOT NULL", (d,)).fetchall()


def user_digest(user_id: int, d: str, min_score: int | None = None, limit: int | None = None) -> dict:
    """Live digest for one user/day: all papers of the day ranked by relevance."""
    rows = digest_rows(d)
    u = db.get().execute("SELECT min_score, max_papers FROM users WHERE id=?", (user_id,)).fetchone()
    min_score = u["min_score"] if min_score is None else min_score
    limit = limit or u["max_papers"]
    if not rows:
        return {"date": d, "total": 0, "shown": 0, "papers": []}
    sc = recommender.score_rows(user_id, [r["emb_idx"] for r in rows])
    if sc is None:
        return {"date": d, "total": len(rows), "shown": 0, "papers": [], "error": "no model (no positive ratings)"}
    order = np.argsort(-sc, kind="stable")
    above = [i for i in order if sc[i] >= min_score]
    out = []
    for i in above[:limit]:
        p = db.paper_row_to_dict(rows[i])
        p["score"] = int(sc[i])
        out.append(p)
    return {"date": d, "total": len(rows), "shown": len(above), "papers": out}


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def user_weekly(user_id: int, monday: str, min_score: int | None = None, limit: int | None = None) -> dict:
    """Weekly digest: every paper posted Mon–Sun of the week starting `monday`, ranked by relevance."""
    a = date.fromisoformat(monday)
    b = a + timedelta(days=6)
    rows = db.get().execute("SELECT * FROM papers WHERE digest_date BETWEEN ? AND ? AND emb_idx IS NOT NULL",
                            (a.isoformat(), b.isoformat())).fetchall()
    u = db.get().execute("SELECT min_score FROM users WHERE id=?", (user_id,)).fetchone()
    min_score = u["min_score"] if min_score is None else min_score
    limit = limit or config.WEEKLY_MAX_PAPERS
    res = {"week_start": a.isoformat(), "week_end": b.isoformat(), "total": len(rows), "shown": 0, "papers": []}
    if not rows:
        return res
    sc = recommender.score_rows(user_id, [r["emb_idx"] for r in rows])
    if sc is None:
        return {**res, "error": "no model (no positive ratings)"}
    order = [i for i in np.argsort(-sc, kind="stable") if sc[i] >= min_score]
    res["shown"] = len(order)
    for i in order[:limit]:
        p = db.paper_row_to_dict(rows[i])
        p["score"] = int(sc[i])
        res["papers"].append(p)
    return res


def _mail_items(papers: list[dict]) -> list[dict]:
    return [{"id": p["id"], "title": p["title"], "authors": p["authors"], "score": p["score"],
             "category_path": category_path(p),
             "notable": json.loads(p["notable_authors"]) if p.get("notable_authors") else {},
             "key_sentence": p.get("key_sentence")} for p in papers[:10]]


def send_weekly(monday: str, only_user: int | None = None) -> dict:
    """E-mail the weekly digest of the week starting `monday` to users who keep the weekly e-mail on."""
    users = db.get().execute("SELECT * FROM users WHERE onboarding_step='done' AND email_enabled=1 AND "
                             "COALESCE(weekly_email,1)=1 AND COALESCE(is_synthetic,0)=0"
                             + (" AND id=?" if only_user else ""), ((only_user,) if only_user else ())).fetchall()
    n = 0
    for u in users:
        wk = user_weekly(u["id"], monday)
        if not wk["papers"]:
            continue
        subj, text, html = mailer.compose_weekly(dict(u), monday, _mail_items(wk["papers"]), wk["total"], wk["shown"])
        mailer.send(dict(u), subj, text, html, digest_date=f"week-{monday}")
        n += 1
    log.info("weekly digest %s: %d e-mails", monday, n)
    return {"week": monday, "emails": n}


def snapshot_and_notify(d: str, send_email: bool = True, only_user: int | None = None) -> dict:
    """Store the ranked list of posting day d per user and e-mail users whose e-mail days include today."""
    users = db.get().execute("SELECT * FROM users WHERE onboarding_step='done'"
                             + (" AND id=?" if only_user else ""), ((only_user,) if only_user else ())).fetchall()
    wd = datetime.now(KST).date().weekday()  # e-mail days refer to the day the mail is sent
    stats = {"users": 0, "emails": 0}
    for u in users:
        dg = user_digest(u["id"], d)
        with db.tx() as c:
            c.execute("DELETE FROM digest_items WHERE user_id=? AND digest_date=?", (u["id"], d))
            c.executemany("INSERT INTO digest_items VALUES (?,?,?,?,?)",
                          [(u["id"], d, p["id"], p["score"], k) for k, p in enumerate(dg["papers"])])
        stats["users"] += 1
        if send_email and u["email_enabled"] and not u["is_synthetic"] and wd in json.loads(u["email_days"] or "[]"):
            items = _mail_items(dg["papers"])
            subj, text, html = mailer.compose_digest(dict(u), d, items, dg["total"], dg["shown"])
            mailer.send(dict(u), subj, text, html, digest_date=d)
            stats["emails"] += 1
    return stats


def fetch_openreview(d: date) -> int:
    n = 0
    since = db.kv_get("openreview_since")
    since_ms = int(since) if since else int((datetime.now(timezone.utc) - timedelta(days=2)).timestamp() * 1000)
    for venue in config.OPENREVIEW_VENUES:
        try:
            papers = openreview.venue_submissions(venue, since_ms=since_ms)
        except openreview.OpenReviewUnavailable as e:
            log.warning("OpenReview %s skipped: %s", venue, e)
            continue
        for p in papers:
            p["digest_date"] = (p.get("published") or d.isoformat())[:10]
        n += db.upsert_papers(papers)
    db.kv_set("openreview_since", str(int(time.time() * 1000)))
    return n


def run_daily(d: date | None = None, fetch: bool = True, label: bool = True, notify: bool = True,
              catch_up: int | None = None) -> dict:
    """Daily update run on day d (default: today in KST).

    Digest dates are arXiv posting dates: the run fetches the papers announced since the last run, files
    each under the day it was posted, refreshes the ranked lists of every day it touched and e-mails the
    digest of the newest posting day."""
    with _run_lock:
        d = d or datetime.now(KST).date()
        if not collect.is_digest_day(d):
            log.info("%s is not a digest day", d)
            return {"date": d.isoformat(), "skipped": True}
        t0 = time.time()
        n_arxiv = n_or = 0
        before = db.get().execute("SELECT COALESCE(MAX(rowid), 0) FROM papers").fetchone()[0]
        if fetch:
            live = d >= datetime.now(KST).date() - timedelta(days=1)
            n_arxiv = collect.collect_digest_day(d, catch_up=(2 if live else 0) if catch_up is None else catch_up)
            n_or = fetch_openreview(d)
            if live and n_arxiv + n_or == 0:
                # arXiv's API often lags the 20:00 ET announcement by a few hours: don't record the
                # run (the scheduler retries every 10 minutes) and don't e-mail an empty digest.
                log.info("daily run %s: no new papers yet, will retry", d)
                return {"date": d.isoformat(), "papers": 0, "retry": True, "seconds": round(time.time() - t0)}
        new_rows = db.get().execute("SELECT id, digest_date FROM papers WHERE rowid > ? AND digest_date IS NOT NULL",
                                    (before,)).fetchall()
        touched = sorted({r["digest_date"] for r in new_rows})
        try:
            reels.scan_inbox()  # reels dropped by the reel pipeline since the last run
        except Exception:
            log.exception("reel inbox scan failed")
        # only this run's papers and recent digest days: archive backfill collected with `grow --fetch-only`
        # is processed by `embed` / `label`, not by the daily run (it would hold the GPU for hours)
        since = (d - timedelta(days=14)).isoformat()
        todo = sorted({r["id"] for r in new_rows} | {r[0] for r in db.get().execute(
            "SELECT id FROM papers WHERE digest_date >= ? AND (emb_idx IS NULL OR field IS NULL)", (since,))})
        n_emb = embed.embed_missing(ids=todo)
        n_lab = labels.label_missing(ids=todo) if label else 0
        n_map = maps.place_new()
        try:  # highly cited authors (green names): this run's papers first, then retries of recent days
            notable.update([r["id"] for r in sorted(new_rows, key=lambda r: r["digest_date"], reverse=True)]
                           + notable.priority_ids())
        except Exception:
            log.exception("notable-author lookup failed")
        latest = touched[-1] if touched else (db.get().execute(
            "SELECT MAX(digest_date) FROM papers WHERE digest_date IS NOT NULL").fetchone()[0])
        for day in touched[:-1]:  # earlier posting days that received late papers: refresh, no e-mail
            snapshot_and_notify(day, send_email=False)
        stats = snapshot_and_notify(latest, send_email=notify) if latest else {"users": 0, "emails": 0}
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO digest_runs VALUES (?,?,?,datetime('now'))",
                      (d.isoformat(), len(new_rows), json.dumps({"arxiv": n_arxiv, "openreview": n_or, "days": touched})))
        res = {"run": d.isoformat(), "digest": latest, "days": touched, "new_papers": len(new_rows), "arxiv_new": n_arxiv,
               "openreview_new": n_or, "embedded": n_emb, "labelled": n_lab, "placed": n_map, **stats,
               "seconds": round(time.time() - t0)}
        log.info("daily run: %s", res)
        return res


def scheduler_loop(stop: threading.Event) -> None:
    """In-process scheduler (KST), checked every 10 minutes:
      * collection: digest days after SR_DAILY_HOUR (10:00) — retried until arXiv has the new papers;
      * daily e-mail: digest days at SR_DAILY_MAIL_HOUR (12:00, noon), once that day's collection is done;
      * weekly e-mail: Mondays at SR_WEEKLY_MAIL_HOUR (10:00) for the previous Mon–Sun."""
    while not stop.is_set():
        now = datetime.now(KST)
        d = now.date()
        try:
            done = db.get().execute("SELECT 1 FROM digest_runs WHERE digest_date=?", (d.isoformat(),)).fetchone()
            if collect.is_digest_day(d) and now.hour >= config.DAILY_RUN_HOUR_KST and not done:
                run_daily(d, notify=False)
                done = db.get().execute("SELECT 1 FROM digest_runs WHERE digest_date=?", (d.isoformat(),)).fetchone()
            if collect.is_digest_day(d) and now.hour >= config.DAILY_MAIL_HOUR_KST and done \
                    and not db.kv_get(f"mail_daily_{d}"):
                latest = db.get().execute("SELECT MAX(digest_date) FROM papers WHERE digest_date IS NOT NULL").fetchone()[0]
                if latest:
                    st = snapshot_and_notify(latest, send_email=True)
                    log.info("daily e-mails for %s: %s", latest, st)
                db.kv_set(f"mail_daily_{d}", latest or "-")
            if d.weekday() == 0 and now.hour >= config.WEEKLY_MAIL_HOUR_KST:
                monday = (week_start(d) - timedelta(days=7)).isoformat()
                if not db.kv_get(f"mail_weekly_{monday}"):
                    send_weekly(monday)
                    db.kv_set(f"mail_weekly_{monday}", d.isoformat())
        except Exception:
            log.exception("scheduler step failed")
        stop.wait(600)
