"""HTTP API + static web app for the recommendation service."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
from datetime import date, datetime, timedelta

import numpy as np
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, embed, maps, pipeline, qa, recommender, reels
from .sources import arxiv

log = logging.getLogger(__name__)
app = FastAPI(title="paper_reels recommendation", version="0.1.0")
app.add_middleware(GZipMiddleware, minimum_size=2000)
_skips: dict[int, set[str]] = {}  # papers skipped during the onboarding survey (per process)


@app.on_event("startup")
def _startup():
    db.init()
    threading.Thread(target=embed.get_model, daemon=True).start()  # warm up GTE for user-added papers
    if config.ENABLE_SCHEDULER:
        stop = threading.Event()
        threading.Thread(target=pipeline.scheduler_loop, args=(stop,), daemon=True).start()
        log.info("daily scheduler enabled (%02d:00 KST)", config.DAILY_RUN_HOUR_KST)
    if os.environ.get("SR_REEL_GENERATOR"):  # follow video-pipeline jobs without blocking requests
        threading.Thread(target=reels.sync_loop, args=(threading.Event(),), daemon=True).start()
        log.info("reel generation connected (%s), job sync every %d s", os.environ["SR_REEL_GENERATOR"], config.REEL_SYNC_S)


# ------------------------------------------------------------------------------------ auth
def hash_pw(pw: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_pw(pw: str, stored: str) -> bool:
    _, s, h = stored.split("$")
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(s)).split("$")[2], h)


def current_user(sr_session: str | None = Cookie(default=None)) -> dict:
    if not sr_session:
        raise HTTPException(401, "login required")
    r = db.get().execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
                         (sr_session,)).fetchone()
    if not r:
        raise HTTPException(401, "session expired")
    return dict(r)


def _login(resp: Response, user_id: int) -> None:
    tok = secrets.token_urlsafe(32)
    with db.tx() as c:
        c.execute("INSERT INTO sessions (token, user_id) VALUES (?,?)", (tok, user_id))
    resp.set_cookie("sr_session", tok, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 90)


class RegisterIn(BaseModel):
    email: str
    name: str
    password: str


class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/auth/register")
def register(body: RegisterIn, resp: Response):
    email = body.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(400, "invalid e-mail address")
    if len(body.password) < 6:
        raise HTTPException(400, "password must have at least 6 characters")
    if db.get().execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise HTTPException(409, "an account with this e-mail already exists")
    with db.tx() as c:
        uid = c.execute("INSERT INTO users (email, name, password_hash, min_score) VALUES (?,?,?,?)",
                        (email, body.name.strip() or email.split("@")[0], hash_pw(body.password),
                         config.DEFAULT_MIN_SCORE)).lastrowid
    _login(resp, uid)
    return {"ok": True, "user_id": uid}


@app.post("/api/auth/login")
def login(body: LoginIn, resp: Response):
    r = db.get().execute("SELECT * FROM users WHERE email=?", (body.email.strip().lower(),)).fetchone()
    if not r or not check_pw(body.password, r["password_hash"]):
        raise HTTPException(401, "wrong e-mail or password")
    _login(resp, r["id"])
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(resp: Response, sr_session: str | None = Cookie(default=None)):
    if sr_session:
        with db.tx() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (sr_session,))
    resp.delete_cookie("sr_session")
    return {"ok": True}


@app.get("/api/me")
def me(u: dict = Depends(current_user)):
    c = db.get()
    n = c.execute("SELECT SUM(rating>0), SUM(rating<0), SUM(origin='seed') FROM ratings WHERE user_id=?", (u["id"],)).fetchone()
    return {"id": u["id"], "email": u["email"], "name": u["name"], "onboarding_step": u["onboarding_step"],
            "email_days": json.loads(u["email_days"]), "email_enabled": bool(u["email_enabled"]),
            "min_score": u["min_score"], "max_papers": u["max_papers"], "weekly_email": bool(u["weekly_email"] if "weekly_email" in u.keys() else 1),
            "mail_hours": {"daily": config.DAILY_MAIL_HOUR_KST, "weekly": config.WEEKLY_MAIL_HOUR_KST}, "likes": n[0] or 0, "dislikes": n[1] or 0,
            "seeds": n[2] or 0, "min_seeds": config.ONBOARD_MIN_SEEDS, "smtp_configured": bool(config.SMTP_HOST),
            "is_admin": reels.is_admin(dict(u))}


# ------------------------------------------------------------------------------- serialise
def _user_state(uid: int, ids: list[str]) -> tuple[dict, set]:
    if not ids:
        return {}, set()
    q = ",".join("?" * len(ids))
    rat = {r[0]: r[1] for r in db.get().execute(f"SELECT paper_id, rating FROM ratings WHERE user_id=? AND paper_id IN ({q})", [uid, *ids])}
    bm = {r[0] for r in db.get().execute(f"SELECT paper_id FROM bookmarks WHERE user_id=? AND paper_id IN ({q})", [uid, *ids])}
    return rat, bm


def _counts(ids: list[str]) -> dict:
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    out = {i: {"likes": 0, "reads": 0} for i in ids}
    for r in db.get().execute(f"SELECT paper_id, SUM(rating>0) FROM ratings WHERE paper_id IN ({q}) GROUP BY paper_id", ids):
        out[r[0]]["likes"] = r[1] or 0
    for r in db.get().execute(f"SELECT paper_id, COUNT(*) FROM reads WHERE paper_id IN ({q}) GROUP BY paper_id", ids):
        out[r[0]]["reads"] = r[1]
    return out


def serialise(uid: int, papers: list[dict], scores: list | None = None) -> list[dict]:
    ids = [p["id"] for p in papers]
    rat, bm = _user_state(uid, ids)
    cnt = _counts(ids)
    nreel = {r[0]: r[1] for r in db.get().execute(
        f"SELECT paper_id, COUNT(*) FROM reels WHERE paper_id IN ({','.join('?' * len(ids))}) GROUP BY paper_id", ids)} if ids else {}
    if scores is None:
        need = [p.get("emb_idx") for p in papers]
        valid = [i for i, e in enumerate(need) if e is not None]
        sc = recommender.score_rows(uid, [need[i] for i in valid]) if valid else None
        scores = [None] * len(papers)
        if sc is not None:
            for k, i in enumerate(valid):
                scores[i] = int(sc[k])
    out = []
    for p, s in zip(papers, scores):
        authors = p.get("authors") or []
        out.append({
            "id": p["id"], "title": p["title"], "authors": authors, "abstract": p["abstract"],
            "published": p.get("published"), "digest_date": p.get("digest_date"), "venue": p.get("venue"),
            "source": p.get("source"), "primary_category": p.get("primary_category"),
            "categories": p.get("categories") or [], "field": p.get("field"), "subfield": p.get("subfield"),
            "sub_subfield": p.get("sub_subfield"), "keywords": p.get("keywords") or [], "method": p.get("method"),
            "key_sentence": p.get("key_sentence"), "url": p.get("url"), "pdf_url": p.get("pdf_url"),
            "comment": p.get("comment"), "score": s, "citations": p.get("citations"),
            "notable_authors": json.loads(p["notable_authors"]) if p.get("notable_authors") else {},
            "n_reels": nreel.get(p["id"], 0),
            "rating": rat.get(p["id"], 0), "bookmarked": p["id"] in bm, **cnt.get(p["id"], {}),
            "on_map": p.get("map_x") is not None,
        })
    return out


def _papers_by_ids(ids: list[str]) -> list[dict]:
    if not ids:
        return []
    rows = db.get().execute(f"SELECT * FROM papers WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    by = {r["id"]: db.paper_row_to_dict(r) for r in rows}
    return [by[i] for i in ids if i in by]


# ------------------------------------------------------------------------- search / import
ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")


_map_lock = threading.Lock()


def _place_bg():
    if _map_lock.acquire(blocking=False):
        try:
            maps.place_new()
        except Exception:
            log.exception("map placement failed")
        finally:
            _map_lock.release()


def import_arxiv(papers: list[dict]) -> list[str]:
    """Store user-found papers, embed them now (needed for scoring) and place them on the map in the background."""
    db.upsert_papers(papers)
    ids = [p["id"] for p in papers]
    embed.embed_ids(ids)
    threading.Thread(target=_place_bg, daemon=True).start()
    return ids


def fts_query(q: str) -> str:
    toks = re.findall(r"[\w\-]+", q.lower())
    return " ".join(f'"{t}"' for t in toks if len(t) > 1)


def _prefix_query(q: str) -> str:
    """FTS5 query for search-as-you-type: all words must match, the last one as a prefix."""
    toks = [t for t in re.findall(r"[\w]+", q.lower()) if t]
    if not toks:
        return ""
    *head, last = toks
    return " ".join(f'"{t}"' for t in head) + (" " if head else "") + f'"{last}"*'


@app.get("/api/search/live")
def search_live(q: str, limit: int = 15, u: dict = Depends(current_user)):
    """Local search-as-you-type (milliseconds, no arXiv call): title matches first, then title/abstract/
    author matches, each ordered by citations."""
    fq = _prefix_query(q)
    if not fq or len(q.strip()) < 2:
        return {"papers": []}
    sql = ("SELECT p.id, p.title, p.authors, p.published, p.citations FROM papers_fts f JOIN papers p ON p.id = f.id "
           "WHERE papers_fts MATCH ? ORDER BY COALESCE(p.citations, 0) DESC, f.rank LIMIT ?")
    try:
        rows = db.get().execute(sql, (f"title : ({fq})", limit)).fetchall()
        if len(rows) < limit:
            seen = {r["id"] for r in rows}
            rows += [r for r in db.get().execute(sql, (fq, limit * 2)).fetchall() if r["id"] not in seen][: limit - len(rows)]
    except Exception as e:  # malformed FTS query while typing
        log.debug("live search %r: %s", q, e)
        return {"papers": []}
    return {"papers": [{"id": r["id"], "title": r["title"], "authors": json.loads(r["authors"] or "[]"),
                        "published": r["published"], "citations": r["citations"]} for r in rows]}


@app.get("/api/search")
def search(q: str, remote: int = 0, sort: str = "relevance", limit: int = 30, u: dict = Depends(current_user)):
    q = q.strip()
    ids: list[str] = []
    m = ARXIV_ID.search(q)
    if m:
        pid = f"arxiv:{m.group(1)}"
        if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
            import_arxiv(arxiv.by_ids([m.group(1)]))
        ids = [pid]
    elif fts_query(q):
        ids = [r[0] for r in db.get().execute(
            "SELECT id FROM papers_fts WHERE papers_fts MATCH ? ORDER BY bm25(papers_fts, 0, 4.0, 1.0, 3.0, 2.0) LIMIT ?",
            (fts_query(q), limit))]
        if remote:
            try:
                found = arxiv.title_search(q, max_results=10)
            except Exception as e:  # arXiv rate limit / outage: local results only
                log.warning("arXiv title search failed: %s", e)
                found = []
            new = [p for p in found if p["id"] not in ids]
            if new:
                import_arxiv(new)
            # exact arXiv hits first: they are what the user typed
            ids = [p["id"] for p in found] + [i for i in ids if i not in {p["id"] for p in found}]
    papers = _papers_by_ids(ids)
    res = serialise(u["id"], papers)
    if sort == "score":
        res.sort(key=lambda p: -(p["score"] if p["score"] is not None else -999))
    return {"papers": res}


# ---------------------------------------------------------------------------- ratings
class RateIn(BaseModel):
    paper_id: str
    rating: int  # 1, -1, 0 (= remove)
    origin: str = "digest"


@app.post("/api/rate")
def rate(body: RateIn, u: dict = Depends(current_user)):
    if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (body.paper_id,)).fetchone():
        raise HTTPException(404, "unknown paper")
    with db.tx() as c:
        if body.rating == 0:
            c.execute("DELETE FROM ratings WHERE user_id=? AND paper_id=?", (u["id"], body.paper_id))
        else:
            c.execute("INSERT INTO ratings (user_id, paper_id, rating, origin) VALUES (?,?,?,?) "
                      "ON CONFLICT(user_id, paper_id) DO UPDATE SET rating=excluded.rating, created_at=datetime('now')",
                      (u["id"], body.paper_id, 1 if body.rating > 0 else -1, body.origin))
    embed.embed_ids([body.paper_id])
    m = recommender.get_model(u["id"])
    return {"ok": True, "model": None if m is None else {"n_pos": m.n_pos, "n_neg": m.n_neg}}


@app.post("/api/read")
def mark_read(body: dict, u: dict = Depends(current_user)):
    with db.tx() as c:
        c.execute("INSERT INTO reads (user_id, paper_id) VALUES (?,?)", (u["id"], body.get("paper_id")))
    return {"ok": True}


# ------------------------------------------------------------------------- onboarding
@app.get("/api/onboarding/next")
def onboarding_next(mode: str = "cited", origin: str = "onboarding", u: dict = Depends(current_user)):
    """Next paper to rate. mode: "cited" (well-known papers) | "recent" (last month, most relevant first).
    origin: which ratings to count (onboarding survey, or "update" for the Update relevance page)."""
    c = db.get()
    seeds = c.execute("SELECT COUNT(*) FROM ratings WHERE user_id=? AND rating>0", (u["id"],)).fetchone()[0]
    n_survey = c.execute("SELECT COUNT(*) FROM ratings WHERE user_id=? AND origin=?", (u["id"], origin)).fetchone()[0]
    if seeds == 0:
        raise HTTPException(400, "add at least one paper you like first")
    if u["onboarding_step"] == "seeds":
        if seeds < config.ONBOARD_MIN_SEEDS:  # same count as the UI (all liked papers)
            raise HTTPException(400, f"add at least {config.ONBOARD_MIN_SEEDS} papers you like first ({seeds} so far)")
        with db.tx() as t:
            t.execute("UPDATE users SET onboarding_step='rating' WHERE id=?", (u["id"],))
    nxt = recommender.next_to_rate(u["id"], exclude=_skips.get(u["id"]), mode="recent" if mode == "recent" else "cited")
    if nxt is None:
        return {"paper": None, "n_rated": n_survey}
    pid, stratum = nxt
    p = serialise(u["id"], _papers_by_ids([pid]))[0]
    return {"paper": p, "stratum": stratum, "n_rated": n_survey, "min": config.ONBOARD_MIN_RATINGS,
            "target": config.ONBOARD_TARGET_RATINGS, "max": None}  # no upper limit: rate as many as you like


@app.post("/api/ratings/reset")
def reset_ratings(u: dict = Depends(current_user)):
    """Forget every rating (liked papers included) and restart the preference setup from step 1.
    Bookmarks, reading history and QA questions are kept."""
    with db.tx() as c:
        n = c.execute("DELETE FROM ratings WHERE user_id=?", (u["id"],)).rowcount
        for t in ("user_models", "digest_items"):
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (u["id"],))
        c.execute("UPDATE users SET onboarding_step='seeds' WHERE id=?", (u["id"],))
    _skips.pop(u["id"], None)
    return {"ok": True, "deleted": n}


@app.post("/api/onboarding/skip")
def onboarding_skip(body: dict, u: dict = Depends(current_user)):
    _skips.setdefault(u["id"], set()).add(body.get("paper_id"))
    return {"ok": True}


@app.post("/api/onboarding/finish")
def onboarding_finish(u: dict = Depends(current_user)):
    if recommender.get_model(u["id"]) is None:
        raise HTTPException(400, "like at least one paper first")
    n_survey = db.get().execute("SELECT COUNT(*) FROM ratings WHERE user_id=? AND origin='onboarding'", (u["id"],)).fetchone()[0]
    if u["onboarding_step"] != "done" and n_survey < config.ONBOARD_MIN_RATINGS:
        raise HTTPException(400, f"rate at least {config.ONBOARD_MIN_RATINGS} papers first ({n_survey} so far)")
    with db.tx() as c:
        c.execute("UPDATE users SET onboarding_step='done' WHERE id=?", (u["id"],))
    d = latest_digest_date()
    if d:
        pipeline.snapshot_and_notify(d, send_email=False, only_user=u["id"])
    return {"ok": True, "digest_date": d}


@app.post("/api/onboarding/restart")
def onboarding_restart(u: dict = Depends(current_user)):
    with db.tx() as c:
        c.execute("UPDATE users SET onboarding_step='seeds' WHERE id=?", (u["id"],))
    return {"ok": True}


# ------------------------------------------------------------------------------ digest
def digest_dates() -> list[str]:
    return [r[0] for r in db.get().execute(
        "SELECT digest_date FROM papers WHERE digest_date IS NOT NULL AND emb_idx IS NOT NULL "
        "GROUP BY digest_date HAVING COUNT(*) > 20 ORDER BY digest_date")]


def latest_digest_date() -> str | None:
    ds = digest_dates()
    return ds[-1] if ds else None


@app.get("/api/digest/dates")
def get_digest_dates(u: dict = Depends(current_user)):
    return {"dates": digest_dates()}


@app.get("/api/digest/{d}")
def get_digest(d: str, min_score: int | None = None, limit: int | None = None, u: dict = Depends(current_user)):
    if d == "latest":
        d = latest_digest_date() or date.today().isoformat()
    dg = pipeline.user_digest(u["id"], d, min_score=min_score, limit=limit)
    dg["papers"] = serialise(u["id"], dg["papers"], [p["score"] for p in dg["papers"]])
    ds = digest_dates()
    dg["prev"] = max([x for x in ds if x < d], default=None)
    dg["next"] = min([x for x in ds if x > d], default=None)
    dg["sources"] = sorted({p["source"] for p in dg["papers"]})
    return dg


def week_starts() -> list[str]:
    days = digest_dates()
    return sorted({pipeline.week_start(date.fromisoformat(x)).isoformat() for x in days})


@app.get("/api/weekly/{w}")
def get_weekly(w: str, min_score: int | None = None, limit: int | None = None, u: dict = Depends(current_user)):
    """Weekly digest (papers posted Mon–Sun of the week starting w, or the latest week), by relevance."""
    weeks = week_starts()
    if w == "latest":
        w = weeks[-1] if weeks else pipeline.week_start(date.today()).isoformat()
    else:
        w = pipeline.week_start(date.fromisoformat(w)).isoformat()
    wk = pipeline.user_weekly(u["id"], w, min_score=min_score, limit=limit)
    wk["papers"] = serialise(u["id"], wk["papers"], [p["score"] for p in wk["papers"]])
    wk["prev"] = max([x for x in weeks if x < w], default=None)
    wk["next"] = min([x for x in weeks if x > w], default=None)
    return wk


@app.get("/api/trending")
def trending(days: int = 7, field: str = "", sort: str = "reads", limit: int = 30, u: dict = Depends(current_user)):
    """Most-read / most-liked papers of the last `days` days across all users; only papers that are
    themselves at most `days` days old (digest day, else publication day)."""
    since = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    newer = (date.today() - timedelta(days=days)).isoformat()
    rows = db.get().execute(
        "SELECT p.*, COALESCE(rd.n,0) AS n_reads, COALESCE(lk.n,0) AS n_likes FROM papers p "
        "LEFT JOIN (SELECT paper_id, COUNT(*) n FROM reads WHERE created_at>=? GROUP BY paper_id) rd ON rd.paper_id=p.id "
        "LEFT JOIN (SELECT paper_id, COUNT(*) n FROM ratings WHERE rating>0 AND created_at>=? GROUP BY paper_id) lk ON lk.paper_id=p.id "
        "WHERE (rd.n IS NOT NULL OR lk.n IS NOT NULL) AND p.emb_idx IS NOT NULL "
        f"AND {RECENT_SQL} >= ?" + (" AND p.field=?" if field else "")
        + f" ORDER BY {'n_likes' if sort == 'likes' else 'n_reads'} DESC, n_likes DESC LIMIT ?",
        (since, since, newer, *( [field] if field else []), limit)).fetchall()
    return {"papers": serialise(u["id"], [db.paper_row_to_dict(r) for r in rows])}


@app.get("/api/interactions")
def interactions(show: str = "all", sort: str = "date", u: dict = Depends(current_user)):
    cond = {"liked": "AND r.rating>0", "disliked": "AND r.rating<0"}.get(show, "")
    rows = db.get().execute(f"SELECT p.*, r.created_at AS rated_at, r.origin FROM ratings r JOIN papers p ON p.id=r.paper_id "
                            f"WHERE r.user_id=? {cond} ORDER BY r.created_at DESC", (u["id"],)).fetchall()
    res = serialise(u["id"], [db.paper_row_to_dict(r) for r in rows])
    for p, r in zip(res, rows):
        p["rated_at"], p["origin"] = r["rated_at"], r["origin"]
    if sort == "relevance":
        res.sort(key=lambda p: -(p["score"] if p["score"] is not None else -999))
    return {"papers": res}


@app.get("/api/bookmarks")
def bookmarks(u: dict = Depends(current_user)):
    ids = [r[0] for r in db.get().execute("SELECT paper_id FROM bookmarks WHERE user_id=? ORDER BY created_at DESC", (u["id"],))]
    return {"papers": serialise(u["id"], _papers_by_ids(ids))}


@app.post("/api/bookmarks")
def toggle_bookmark(body: dict, u: dict = Depends(current_user)):
    pid = body.get("paper_id")
    with db.tx() as c:
        if c.execute("SELECT 1 FROM bookmarks WHERE user_id=? AND paper_id=?", (u["id"], pid)).fetchone():
            c.execute("DELETE FROM bookmarks WHERE user_id=? AND paper_id=?", (u["id"], pid))
            return {"bookmarked": False}
        c.execute("INSERT INTO bookmarks (user_id, paper_id) VALUES (?,?)", (u["id"], pid))
    return {"bookmarked": True}


# ------------------------------------------------------------------------------- reels / QA
RECENT_SQL = "COALESCE(p.digest_date, substr(p.published, 1, 10))"  # the day a paper counts as new


def _recent(ids: list[str], days: int = 7) -> list[str]:
    """Keep the papers that are at most `days` days old (Trending shows only the last week)."""
    if not ids:
        return []
    newer = (date.today() - timedelta(days=days)).isoformat()
    ok = {r[0] for i in range(0, len(ids), 900) for r in db.get().execute(
        f"SELECT p.id FROM papers p WHERE {RECENT_SQL} >= ? AND p.id IN ({','.join('?' * len(ids[i:i + 900]))})",
        (newer, *ids[i:i + 900]))}
    return [i for i in ids if i in ok]

def latest_digest_dates(n: int = 3) -> list[str]:
    return [r[0] for r in db.get().execute(
        "SELECT DISTINCT digest_date FROM papers WHERE digest_date IS NOT NULL ORDER BY digest_date DESC LIMIT ?", (n,))]


@app.get("/api/reels/feed")
def reels_feed(limit: int = 40, digest: str = "", week: str = "", paper: str = "", u: dict = Depends(current_user)):
    """See _reels_feed; `week=<monday>|latest` gives the reels view of a weekly digest; `paper` makes sure
    that paper is in the feed and returns its index as `start` (the "View as reel" link in list view)."""
    res = _weekly_feed(limit, week, u) if week else _reels_feed(limit, digest, u)
    if paper:
        ids = [it["id"] for it in res["items"]]
        if paper not in ids:
            extra = serialise(u["id"], _papers_by_ids([paper]))
            if extra:
                rl = reels.reels_for([paper]).get(paper, [])
                res["items"].insert(0, {**extra[0], "reason": "selected", "reels": rl,
                                        "reel_request": None if rl else reels.request_status(paper)})
                ids.insert(0, paper)
        res["start"] = ids.index(paper) if paper in ids else 0
    return res


def _weekly_feed(limit: int, week: str, u: dict) -> dict:
    wk = get_weekly(week, limit=limit, u=u)
    ids = [p["id"] for p in wk["papers"]]
    rl = reels.reels_for(ids)
    with_reel = sorted((p for p in wk["papers"] if rl.get(p["id"])), key=lambda p: -(p["score"] or -999))
    order = [p["id"] for p in with_reel] + [i for i in ids if not rl.get(i)]
    by = {p["id"]: p for p in wk["papers"]}
    return {"items": [{**by[i], "reason": "weekly", "reels": rl.get(i, []),
                       "reel_request": None if rl.get(i) else reels.request_status(i)} for i in order[:limit]],
            "week": wk["week_start"], "week_end": wk["week_end"],
            "qa_connected": qa.backend_name() != qa.NOT_CONNECTED, "reel_generator": bool(os.environ.get("SR_REEL_GENERATOR")),
            "can_generate": bool(os.environ.get("SR_REEL_GENERATOR")) and reels.is_admin(dict(u))}


def _reels_feed(limit: int, digest: str, u: dict) -> dict:
    """Trending feed of reels. Order: papers that have a reel (most relevant first), then papers trending
    among all users and the most relevant new papers for this user, interleaved. Papers without a reel
    are returned too (the UI shows a cover and a 'Request a reel' button).

    With `digest=<date>|latest` it is the video version of that day's Daily Digest (the e-mail link on
    phones): reels first, then the day's digest papers above the user's threshold, by relevance."""
    c = db.get()
    if digest:
        d = latest_digest_dates(1)[0] if digest == "latest" and latest_digest_dates(1) else digest
        day = [p["id"] for p in pipeline.user_digest(u["id"], d, limit=limit)["papers"]]
        papers = {p["id"]: p for p in serialise(u["id"], _papers_by_ids(day))}  # only that day's digest
        rl = reels.reels_for(list(papers))
        first = sorted((i for i in papers if rl.get(i)), key=lambda i: (i not in day, -(papers[i]["score"] or -999)))
        ids = list(dict.fromkeys(first + day))[:limit]
        return {"items": [{**papers[i], "reason": "digest" if i in day else "reel", "reels": rl.get(i, []),
                           "reel_request": None if rl.get(i) else reels.request_status(i)} for i in ids],
                "digest": d, "qa_connected": qa.backend_name() != qa.NOT_CONNECTED,
                "reel_generator": bool(os.environ.get("SR_REEL_GENERATOR")),
            "can_generate": bool(os.environ.get("SR_REEL_GENERATOR")) and reels.is_admin(dict(u))}
    with_reel = _recent([r[0] for r in c.execute("SELECT paper_id FROM reels GROUP BY paper_id ORDER BY MAX(created_at) DESC")])
    since = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    trend = [r[0] for r in c.execute(
        "SELECT paper_id, COUNT(*) n FROM (SELECT paper_id FROM reads WHERE created_at>=? UNION ALL "
        "SELECT paper_id FROM ratings WHERE rating>0 AND created_at>=?) GROUP BY paper_id ORDER BY n DESC LIMIT ?",
        (since, since, limit * 5))]
    trend = _recent(trend)[:limit]
    foryou: list[str] = []
    for d in latest_digest_dates(2):
        foryou += [p["id"] for p in pipeline.user_digest(u["id"], d, limit=limit)["papers"]]
    papers = {p["id"]: p for p in serialise(u["id"], _papers_by_ids(list(dict.fromkeys(with_reel + trend + foryou))))}
    reason: dict[str, str] = {}
    first = sorted((i for i in with_reel if i in papers), key=lambda i: -(papers[i]["score"] or -999))
    for i in first:
        reason[i] = "reel"
    rest = [x for pair in zip(trend, foryou[: len(trend)]) for x in pair] + trend[len(foryou):] + foryou[len(trend):]
    for i in rest:
        if i in papers and i not in reason:
            reason[i] = "trending" if i in trend else "for you"
    ids = list(reason)[:limit]
    rl = reels.reels_for(ids)
    return {"items": [{**papers[i], "reason": reason[i], "reels": rl.get(i, []),
                       "reel_request": None if rl.get(i) else reels.request_status(i)} for i in ids],
            "qa_connected": qa.backend_name() != qa.NOT_CONNECTED,
            "reel_generator": bool(os.environ.get("SR_REEL_GENERATOR")),
            "can_generate": bool(os.environ.get("SR_REEL_GENERATOR")) and reels.is_admin(dict(u))}


@app.get("/api/reels/paper/{pid:path}")
def paper_reels(pid: str, u: dict = Depends(current_user)):
    return {"reels": reels.reels_for([pid]).get(pid, []), "request": reels.request_status(pid)}


@app.post("/api/reels/request")
def request_reel(body: dict, u: dict = Depends(current_user)):
    pid = body.get("paper_id", "")
    if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
        raise HTTPException(404, "unknown paper")
    return reels.request_reel(pid, dict(u))


@app.get("/api/reels/requests")
def reel_requests(u: dict = Depends(current_user)):
    """Generation requests and their job state (admins only)."""
    if not reels.is_admin(dict(u)):
        raise HTTPException(403, "admins only")
    rows = db.get().execute("SELECT r.*, p.title FROM reel_requests r LEFT JOIN papers p ON p.id=r.paper_id "
                            "ORDER BY r.updated_at DESC LIMIT 200").fetchall()
    return {"requests": [dict(r) for r in rows]}


class ReelIn(BaseModel):
    paper_id: str
    video: str
    title: str | None = None
    thumbnail: str | None = None
    duration: float | None = None
    style: str | None = None
    lang: str | None = None
    creator: str | None = None
    transcript: str | None = None
    meta: dict | None = None
    reel_id: str | None = None


@app.post("/api/reels")
def add_reel(body: ReelIn, x_reel_token: str = Header(default="")):
    """Register a reel produced by the reel-generation pipeline (token: SR_REEL_TOKEN)."""
    tok = os.environ.get("SR_REEL_TOKEN", "")
    if not tok or not hmac.compare_digest(tok, x_reel_token):
        raise HTTPException(403, "set SR_REEL_TOKEN on the server and send it as X-Reel-Token")
    try:
        return reels.register_reel(**body.model_dump(), source="api")
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/qa")
def qa_history(paper_id: str, u: dict = Depends(current_user)):
    return {"messages": qa.history(u["id"], paper_id), "backend": qa.backend_name(),
            "connected": qa.backend_name() != qa.NOT_CONNECTED}


@app.delete("/api/qa")
def qa_clear(paper_id: str, id: int | None = None, u: dict = Depends(current_user)):
    """Clear the reader's own chat history on a paper (`id` = only that question and its answer)."""
    return {"deleted": qa.clear(u["id"], paper_id, id)}


class QAIn(BaseModel):
    paper_id: str
    question: str
    reel_id: str | None = None
    t: float | None = None  # seconds into the reel the question is about


@app.post("/api/qa")
def qa_ask(body: QAIn, u: dict = Depends(current_user)):
    q = body.question.strip()
    if not q:
        raise HTTPException(400, "empty question")
    p = _papers_by_ids([body.paper_id])
    if not p:
        raise HTTPException(404, "unknown paper")
    reel = db.get().execute("SELECT * FROM reels WHERE id=?", (body.reel_id,)).fetchone() if body.reel_id else None
    return qa.ask(u["id"], p[0], q[:2000], dict(reel) if reel else None, body.t)


@app.api_route("/api/unsubscribe", methods=["GET", "POST"], response_class=HTMLResponse)
def unsubscribe(u: int, t: str):
    """One-click unsubscribe from the digest e-mail (List-Unsubscribe header or footer link; no login)."""
    from . import mailer

    if not hmac.compare_digest(mailer.unsubscribe_token(u), t):
        raise HTTPException(403, "invalid unsubscribe link")
    with db.tx() as c:
        c.execute("UPDATE users SET email_enabled=0 WHERE id=?", (u,))
    return ("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>Unsubscribed</title>"
            "<body style='font-family:Arial,sans-serif;max-width:480px;margin:60px auto;padding:0 16px;color:#28343a'>"
            "<h2 style='color:#133e3b'>You are unsubscribed</h2><p>ScholarShorts will no longer e-mail your digest. "
            "Your daily digest stays available on the site, and you can turn e-mails back on in "
            f"<a href='{config.base_url()}/#/settings' style='color:#147d73'>Settings</a>.</p></body>")


@app.get("/api/paper/{pid:path}")
def paper(pid: str, u: dict = Depends(current_user)):
    rows = _papers_by_ids([pid])
    if not rows:
        raise HTTPException(404, "unknown paper")
    p = serialise(u["id"], rows)[0]
    sim = []
    if rows[0].get("emb_idx") is not None:
        nn = recommender.similar(rows[0]["emb_idx"], k=8)
        idmap = {r[1]: r[0] for r in db.get().execute(
            f"SELECT id, emb_idx FROM papers WHERE emb_idx IN ({','.join('?' * len(nn))})", [i for i, _ in nn])}
        sim_rows = _papers_by_ids([idmap[i] for i, _ in nn if i in idmap])
        sim = serialise(u["id"], sim_rows)
        for s, (_, cs) in zip(sim, [x for x in nn if x[0] in idmap]):
            s["similarity"] = round(cs, 3)
    return {"paper": p, "similar": sim}


# ------------------------------------------------------------------------------- maps
@app.get("/api/fields")
def fields(u: dict = Depends(current_user)):
    """Field names for filters (cheap: no map payload)."""
    return {"fields": maps.payload().get("fields", [])}


@app.get("/api/map")
def map_data(request: Request, u: dict = Depends(current_user)):
    """The map payload is large (~2 MB gzipped) and changes only when papers are placed: serve map.json
    with an ETag so browsers revalidate (304) instead of downloading it again."""
    payload = maps.payload()  # (re)builds map.json if needed
    st = maps.MAP_JSON.stat() if maps.MAP_JSON.exists() else None
    etag = f'"map-{int(st.st_mtime)}-{st.st_size}"' if st else None
    headers = {"Cache-Control": "private, no-cache"} | ({"ETag": etag} if etag else {})
    sent = [t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")]
    if etag and etag in sent:  # proxies (Cloudflare) weaken the ETag when they compress: compare without W/
        return Response(status_code=304, headers=headers)
    if st:
        return Response(maps.MAP_JSON.read_bytes(), media_type="application/json", headers=headers)
    return JSONResponse(payload, headers=headers)


@app.get("/api/map/me")
def map_me(u: dict = Depends(current_user)):
    """Per-point relevance for the current user (aligned with /api/map points) and voted papers."""
    pts = maps.payload()["points"]["id"]
    rows = {r[0]: r[1] for r in db.get().execute("SELECT id, emb_idx FROM papers WHERE map_x IS NOT NULL")}
    idx = [rows.get(i) for i in pts]
    sc = recommender.score_rows(u["id"], [i if i is not None else 0 for i in idx])
    votes = {r[0]: r[1] for r in db.get().execute("SELECT paper_id, rating FROM ratings WHERE user_id=?", (u["id"],))}
    return {"scores": [] if sc is None else sc.tolist(), "votes": votes}


# ------------------------------------------------------------------------- settings / mail
class SettingsIn(BaseModel):
    name: str | None = None
    email_days: list[int] | None = None
    email_enabled: bool | None = None
    min_score: int | None = None
    max_papers: int | None = None
    weekly_email: bool | None = None


@app.put("/api/settings")
def update_settings(body: SettingsIn, u: dict = Depends(current_user)):
    with db.tx() as c:
        if body.name is not None:
            c.execute("UPDATE users SET name=? WHERE id=?", (body.name, u["id"]))
        if body.email_days is not None:
            c.execute("UPDATE users SET email_days=? WHERE id=?", (json.dumps(sorted({d for d in body.email_days if 0 <= d <= 6})), u["id"]))
        if body.email_enabled is not None:
            c.execute("UPDATE users SET email_enabled=? WHERE id=?", (int(body.email_enabled), u["id"]))
        if body.min_score is not None:
            c.execute("UPDATE users SET min_score=? WHERE id=?", (max(-100, min(100, body.min_score)), u["id"]))
        if body.weekly_email is not None:
            c.execute("UPDATE users SET weekly_email=? WHERE id=?", (int(body.weekly_email), u["id"]))
        if body.max_papers is not None:
            c.execute("UPDATE users SET max_papers=? WHERE id=?", (max(5, min(500, body.max_papers)), u["id"]))
    return {"ok": True}


@app.post("/api/digest/{d}/send")
def send_digest_now(d: str, u: dict = Depends(current_user)):
    """Send (or write to the outbox) the digest e-mail for day d to the current user right away."""
    if d == "latest":
        d = latest_digest_date() or date.today().isoformat()
    dg = pipeline.user_digest(u["id"], d)
    items = [{"id": p["id"], "title": p["title"], "authors": p["authors"], "score": p["score"],
              "category_path": pipeline.category_path(p),
              "notable": json.loads(p["notable_authors"]) if p.get("notable_authors") else {},
                      "key_sentence": p.get("key_sentence")} for p in dg["papers"][:10]]
    from . import mailer

    subj, text, html = mailer.compose_digest(u, d, items, dg["total"], dg["shown"])
    return {"status": mailer.send(u, subj, text, html, digest_date=d)}


@app.get("/api/mailbox")
def mailbox(u: dict = Depends(current_user)):
    rows = db.get().execute("SELECT id, to_addr, subject, digest_date, status, error, created_at FROM emails "
                            "WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],)).fetchall()
    return {"emails": [dict(r) for r in rows]}


@app.get("/api/mailbox/{eid}", response_class=HTMLResponse)
def mailbox_item(eid: int, u: dict = Depends(current_user)):
    r = db.get().execute("SELECT html FROM emails WHERE id=? AND user_id=?", (eid, u["id"])).fetchone()
    if not r:
        raise HTTPException(404)
    return HTMLResponse(r["html"])


@app.get("/api/stats")
def stats():
    c = db.get()
    r = c.execute("SELECT COUNT(*), SUM(in_archive), SUM(emb_idx IS NOT NULL), SUM(field IS NOT NULL), "
                  "SUM(map_x IS NOT NULL), SUM(source='openreview') FROM papers").fetchone()
    runs = [dict(x) for x in c.execute("SELECT * FROM digest_runs ORDER BY digest_date DESC LIMIT 10")]
    return {"papers": r[0], "archive": r[1], "embedded": r[2], "labelled": r[3], "on_map": r[4],
            "openreview": r[5], "users": c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "digest_dates": digest_dates(), "runs": runs}


@app.get("/api/eval")
def eval_results():
    p = config.DATA_DIR / "eval" / "results.json"
    if not p.exists():
        return {"available": False}
    return json.loads(p.read_text())


# ------------------------------------------------------------------------------- static
@app.get("/")
def index():
    return FileResponse(config.WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=config.WEB_DIR), name="static")
config.REELS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/reels", StaticFiles(directory=config.REELS_DIR), name="reels")
