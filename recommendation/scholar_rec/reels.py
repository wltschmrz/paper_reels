"""Reels (short-form videos about a paper): storage, feed and the integration point for reel generation.

The reel-generation pipeline is built by another team (backend/ on the main branch). This module is the
contract between that pipeline and the recommender; nothing here assumes how a reel is made.

How a reel gets into the app (any of):
  1. Python:   reels.register_reel(paper_id, video="path/or/url.mp4", title=..., transcript=...)
  2. HTTP:     POST /api/reels  (header `X-Reel-Token: $SR_REEL_TOKEN`) with the same fields as JSON
  3. Folder:   drop  <REELS_DIR>/inbox/<arxiv id>/<name>.mp4  (+ optional <name>.json with the fields below
               and <name>.jpg thumbnail), then `python -m scholar_rec reels scan`  (also run by the daily job)

Fields: paper_id (e.g. "arxiv:2610.20674" or "2610.20674"), video (local file or http(s) URL), title,
thumbnail, duration (s), style, lang, creator, transcript (plain text or SRT; used as QA context), meta (dict).

Generation requests: users can press "Request a reel" on a paper without one; requests are stored in
`reel_requests`. If SR_REEL_GENERATOR="package.module:function" is set and an admin asks (SR_ADMIN_EMAILS or
users.is_admin), that function is called in a background thread as  fn(paper: dict) and returns either
dict(video=..., **fields) (registered at once) or dict(job_id=...) for long jobs; then the module's
`poll(request) -> {"status", "stage", "progress", "error", "reel"?}` is called by sync_generation() until the
job is done. scholar_rec.reel_generator connects the ScholarShorts video pipeline (backend/) this way.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path

from . import config, db

log = logging.getLogger(__name__)
MEDIA_PREFIX = "/media/reels/"


def norm_paper_id(pid: str) -> str:
    pid = pid.strip()
    if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?|[a-z\-]+(\.[A-Z]{2})?/\d{7}(v\d+)?", pid):
        pid = "arxiv:" + re.sub(r"v\d+$", "", pid)
    return pid


def _srt_to_text(s: str) -> str:
    if "-->" not in s:
        return s.strip()
    return " ".join(c["text"] for c in _srt_cues(s))


def _ts(x: str) -> float:
    h, m, rest = x.strip().replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def _srt_cues(s: str) -> list[dict]:
    """[{start, end, text}] from SRT (transcripts are stored raw so questions can refer to a moment)."""
    cues = []
    for block in re.split(r"\n\s*\n", s.strip()):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        tl = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if tl is None:
            continue
        a, b = lines[tl].split("-->")
        cues.append({"start": _ts(a), "end": _ts(b.split()[0]), "text": " ".join(lines[tl + 1:])})
    return cues


def _store_file(src: str, reel_id: str, kind: str) -> str:
    """Copy a local file into REELS_DIR and return its public URL (URLs are kept as they are)."""
    if re.match(r"https?://|/", src) and not os.path.exists(src):
        return src
    p = Path(src)
    if not p.exists():
        raise FileNotFoundError(src)
    config.REELS_DIR.mkdir(parents=True, exist_ok=True)
    dst = config.REELS_DIR / f"{reel_id}{'' if kind == 'video' else '_thumb'}{p.suffix.lower()}"
    if p.resolve() != dst.resolve():
        shutil.copyfile(p, dst)
    return MEDIA_PREFIX + dst.name


def register_reel(paper_id: str, video: str, title: str | None = None, thumbnail: str | None = None,
                  duration: float | None = None, style: str | None = None, lang: str | None = None,
                  creator: str | None = None, transcript: str | None = None, meta: dict | None = None,
                  source: str = "api", reel_id: str | None = None) -> dict:
    paper_id = norm_paper_id(paper_id)
    if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (paper_id,)).fetchone():
        if paper_id.startswith("arxiv:"):  # make sure the paper exists (and gets embedded/labelled later)
            from .sources import arxiv
            db.upsert_papers(arxiv.by_ids([paper_id.split(":", 1)[1]]))
        if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (paper_id,)).fetchone():
            raise ValueError(f"unknown paper {paper_id}")
    rid = reel_id or "r_" + hashlib.sha1(f"{paper_id}|{video}|{title}".encode()).hexdigest()[:12]
    row = dict(id=rid, paper_id=paper_id, title=title, video_url=_store_file(video, rid, "video"),
               thumbnail_url=_store_file(thumbnail, rid, "thumb") if thumbnail else None, duration=duration,
               style=style, lang=lang, creator=creator, transcript=transcript.strip() if transcript else None,
               meta=json.dumps(meta or {}, ensure_ascii=False), source=source)
    with db.tx() as c:
        c.execute(f"INSERT OR REPLACE INTO reels ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        c.execute("UPDATE reel_requests SET status='done', updated_at=datetime('now') WHERE paper_id=?", (paper_id,))
    log.info("registered reel %s for %s", rid, paper_id)
    return reel_dict(db.get().execute("SELECT * FROM reels WHERE id=?", (rid,)).fetchone())


def reel_dict(r) -> dict:
    d = dict(r)
    d["meta"] = json.loads(d.get("meta") or "{}")
    d["has_transcript"] = bool(d.get("transcript"))
    d.pop("transcript", None)
    return d


def reels_for(paper_ids: list[str]) -> dict[str, list[dict]]:
    if not paper_ids:
        return {}
    out: dict[str, list[dict]] = {}
    q = f"SELECT * FROM reels WHERE paper_id IN ({','.join('?' * len(paper_ids))}) ORDER BY created_at DESC"
    for r in db.get().execute(q, paper_ids):
        out.setdefault(r["paper_id"], []).append(reel_dict(r))
    return out


def transcript(reel_id: str) -> str | None:
    r = db.get().execute("SELECT transcript FROM reels WHERE id=?", (reel_id,)).fetchone()
    return _srt_to_text(r[0]) if r and r[0] else None


def transcript_window(reel_id: str, t: float, span: float = 8.0) -> str | None:
    """Narration around second t of the reel (cues overlapping [t-span, t+span/2]); None without timings."""
    r = db.get().execute("SELECT transcript FROM reels WHERE id=?", (reel_id,)).fetchone()
    if not r or not r[0] or "-->" not in r[0]:
        return None
    cues = [c for c in _srt_cues(r[0]) if c["end"] >= t - span and c["start"] <= t + span / 2]
    return " ".join(c["text"] for c in cues) or None


def scan_inbox() -> int:
    """Register every <inbox>/<paper>/<name>.mp4 (with optional .json/.jpg/.srt sidecars) and move it out."""
    inbox = config.REELS_DIR / "inbox"
    n = 0
    for mp4 in sorted(inbox.glob("*/*.mp4")) if inbox.exists() else []:
        side = {}
        if mp4.with_suffix(".json").exists():
            side = json.loads(mp4.with_suffix(".json").read_text())
        thumb = next((str(mp4.with_suffix(e)) for e in (".jpg", ".png", ".webp") if mp4.with_suffix(e).exists()), None)
        srt = mp4.with_suffix(".srt")
        try:
            register_reel(side.pop("paper_id", mp4.parent.name), str(mp4), thumbnail=side.pop("thumbnail", thumb),
                          transcript=side.pop("transcript", srt.read_text() if srt.exists() else None),
                          source="inbox", **{k: v for k, v in side.items() if k in
                                             ("title", "duration", "style", "lang", "creator", "meta", "reel_id")})
            done = inbox.parent / "imported" / mp4.parent.name
            done.mkdir(parents=True, exist_ok=True)
            for f in mp4.parent.glob(mp4.stem + ".*"):
                shutil.move(str(f), done / f.name)
            n += 1
        except Exception:
            log.exception("could not register %s", mp4)
    return n


# --------------------------------------------------------------------------- generation requests
# reel_requests.status:  requested (saved; generation not started: no generator, or asked by a non-admin)
#                        pending -> running -> review (validated, awaiting publication) -> done | failed
# Only `done` requests have a reel, and only published (validated) videos are registered.
ACTIVE = ("pending", "running", "review")
_sync_lock = threading.Lock()


def _generator():
    spec = os.environ.get("SR_REEL_GENERATOR", "")
    if not spec:
        return None
    mod, fn = spec.split(":")
    return getattr(importlib.import_module(mod), fn)


def _poller():
    spec = os.environ.get("SR_REEL_GENERATOR", "")
    return getattr(importlib.import_module(spec.split(":")[0]), "poll", None) if spec else None


def is_admin(user: dict | None) -> bool:
    """Accounts allowed to start (paid) reel generation: users.is_admin or SR_ADMIN_EMAILS."""
    if not user:
        return False
    return bool(user.get("is_admin")) or (user.get("email") or "").lower() in config.ADMIN_EMAILS


def _set(paper_id: str, **fields) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    with db.tx() as c:
        c.execute(f"UPDATE reel_requests SET {sets}, updated_at=datetime('now') WHERE paper_id=?", [*fields.values(), paper_id])


def _start(paper_id: str, gen) -> dict:
    """Call the generator (blocking for submit-style generators only for the HTTP submission)."""
    paper = db.paper_row_to_dict(db.get().execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone())
    try:
        _set(paper_id, status="pending", error=None, job_id=None, stage=None, progress=0)
        res = dict(gen(paper))
        if res.get("video"):  # synchronous generator: the video is ready
            register_reel(paper_id, res.pop("video"), source="generator",
                          **{k: v for k, v in res.items() if k in REEL_FIELDS})
            return {"status": "done"}
        if not res.get("job_id"):
            raise RuntimeError("generator returned neither a video nor a job_id")
        _set(paper_id, status="pending", job_id=res["job_id"], backend_paper_id=res.get("backend_paper_id"),
             preset_id=res.get("preset_id"))
        return {"status": "pending", "job_id": res["job_id"]}
    except Exception as e:
        log.exception("reel generation failed for %s", paper_id)
        _set(paper_id, status="failed", error=str(e)[:500])
        return {"status": "failed", "error": str(e)[:500]}


REEL_FIELDS = ("title", "thumbnail", "duration", "style", "lang", "creator", "transcript", "meta", "reel_id")


def request_reel(paper_id: str, user: dict | int | None, background: bool = True) -> dict:
    """A user asks for a reel. Generation starts only for admins, never twice, and not if a reel exists."""
    user = user if isinstance(user, dict) or user is None else {"id": user}
    uid = (user or {}).get("id")
    if db.get().execute("SELECT 1 FROM reels WHERE paper_id=?", (paper_id,)).fetchone():
        return {"status": "exists", "message": "This paper already has a reel."}
    cur = request_status(paper_id)
    if cur and cur["status"] in ACTIVE:
        with db.tx() as c:
            c.execute("UPDATE reel_requests SET n_requests=n_requests+1 WHERE paper_id=?", (paper_id,))
        return {"status": cur["status"], "job_id": cur.get("job_id"), "message": "A reel for this paper is already being made."}
    with db.tx() as c:
        c.execute("INSERT INTO reel_requests (paper_id, user_id, status) VALUES (?,?, 'requested') ON CONFLICT(paper_id) DO UPDATE "
                  "SET n_requests=n_requests+1, updated_at=datetime('now')", (paper_id, uid))
    gen = _generator()
    if gen is None:
        return {"status": "requested", "generator": None,
                "message": "Reel generation is not connected yet; the request is saved for the reel pipeline."}
    if not is_admin(user):
        _set(paper_id, status="requested")
        return {"status": "requested", "generator": os.environ["SR_REEL_GENERATOR"],
                "message": "Request saved. An administrator starts reel generation."}
    _set(paper_id, status="pending", requested_by=uid, error=None)
    if not background:
        return _start(paper_id, gen)
    threading.Thread(target=_start, args=(paper_id, gen), daemon=True).start()
    return {"status": "pending", "generator": os.environ["SR_REEL_GENERATOR"], "message": "Reel generation queued."}


def request_status(paper_id: str) -> dict | None:
    r = db.get().execute("SELECT * FROM reel_requests WHERE paper_id=?", (paper_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    if d["status"] == "queued":  # requests saved before generation states existed
        d["status"] = "requested"
    return d


def sync_generation() -> dict:
    """Advance active generation requests (called periodically). Registers reels of published jobs."""
    poll = _poller()
    counts: dict[str, int] = {}
    if poll is None or not _sync_lock.acquire(blocking=False):
        return counts
    try:
        rows = db.get().execute(f"SELECT * FROM reel_requests WHERE job_id IS NOT NULL AND status IN "
                                f"({','.join('?' * len(ACTIVE))})", ACTIVE).fetchall()
        for r in rows:
            req = dict(r)
            try:
                st = poll(req)
            except Exception as e:
                log.warning("could not poll job %s for %s: %s", req["job_id"], req["paper_id"], e)
                counts["unreachable"] = counts.get("unreachable", 0) + 1
                continue
            fields = {k: st.get(k) for k in ("status", "stage", "progress", "error")}
            reel = st.get("reel")
            if reel:
                try:
                    register_reel(req["paper_id"], reel.pop("video"), source="generator",
                                  **{k: v for k, v in reel.items() if k in REEL_FIELDS})
                except Exception as e:
                    log.exception("could not register the reel of job %s", req["job_id"])
                    fields.update(status="failed", error=f"registration failed: {e}"[:500])
                finally:
                    if st.get("workdir"):
                        shutil.rmtree(st["workdir"], ignore_errors=True)
            _set(req["paper_id"], **fields)
            counts[fields["status"]] = counts.get(fields["status"], 0) + 1
        return counts
    finally:
        _sync_lock.release()


def sync_loop(stop: threading.Event) -> None:
    while not stop.wait(config.REEL_SYNC_S):
        try:
            if db.get().execute(f"SELECT 1 FROM reel_requests WHERE job_id IS NOT NULL AND status IN "
                                f"({','.join('?' * len(ACTIVE))}) LIMIT 1", ACTIVE).fetchone():
                sync_generation()
        except Exception:
            log.exception("reel sync failed")


def import_jobs(limit: int | None = None) -> dict:
    """Register reels of every job the pipeline has published (pre-generated demo reels). Idempotent."""
    from . import paper_ids, reel_generator

    limit = limit or config.REEL_BATCH_MAX
    done = {r[0] for r in db.get().execute("SELECT id FROM reels")}
    out = {"registered": [], "skipped": [], "failed": []}
    for short in reel_generator.published_jobs():
        if len(out["registered"]) >= limit:
            break
        rid = "gen_" + short["id"][:12]
        pid = paper_ids.from_backend(short.get("paperId", "")) or next(
            (r[0] for r in db.get().execute("SELECT paper_id FROM reel_requests WHERE backend_paper_id=?",
                                            (short.get("paperId"),))), None)
        if rid in done or pid is None:
            out["skipped"].append(short["id"])
            continue
        work = Path(tempfile.mkdtemp(prefix="reel_", dir=config.tmp_dir()))
        try:
            reel = reel_generator.collect(short["id"], work)
            register_reel(pid, reel.pop("video"), source="generator", **{k: v for k, v in reel.items() if k in REEL_FIELDS})
            out["registered"].append(rid)
        except Exception as e:
            log.exception("could not import job %s", short["id"])
            out["failed"].append(f"{short['id']}: {e}"[:200])
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return out


def generate_batch(paper_ids_: list[str], user: dict, limit: int | None = None) -> list[dict]:
    """Queue generation for several papers (admin CLI). Papers with a reel or an active request are skipped."""
    limit = limit or config.REEL_BATCH_MAX
    out = []
    for pid in [norm_paper_id(p) for p in paper_ids_][:limit]:
        if not db.get().execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
            out.append({"paper_id": pid, "status": "unknown paper"})
            continue
        out.append({"paper_id": pid, **request_reel(pid, user, background=False)})
    return out


# --------------------------------------------------------------------------- demo data from the main branch
MAIN_SHORTS = "src/data/shorts.json"
MAIN_TRANSCRIPTS = {  # reel id on main -> narration captions shipped with the experiments
    "flowmap-v2-anthropic": "docs/experiments/flowmap-v2/anthropic/captions.srt",
    "flowmap-v2-openai": "docs/experiments/flowmap-v2/openai/captions.srt",
}


def import_main_branch(repo: Path | None = None, ref: str = "origin/main") -> int:
    """Register the reels that ship with the main branch (public/videos) as demo data."""
    import subprocess

    repo = repo or config.REC_DIR.parent
    git = lambda *a, **k: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, **k).stdout
    shorts = json.loads(git("show", f"{ref}:{MAIN_SHORTS}"))
    tmp = config.REELS_DIR / "_main"
    tmp.mkdir(parents=True, exist_ok=True)
    n = 0
    for s in shorts:
        if not s.get("videoUrl"):
            continue
        files = {}
        for key in ("videoUrl", "thumbnailUrl"):
            if s.get(key):
                dst = tmp / Path(s[key]).name
                dst.write_bytes(git("show", f"{ref}:public/{s[key]}"))
                files[key] = str(dst)
        tr = None
        if s["id"] in MAIN_TRANSCRIPTS:
            try:
                tr = git("show", f"{ref}:{MAIN_TRANSCRIPTS[s['id']]}").decode()
            except Exception:
                tr = None
        register_reel(s["paperId"], files["videoUrl"], title=s.get("title"), thumbnail=files.get("thumbnailUrl"), transcript=tr,
                      duration=s.get("duration"), style=s.get("style"), lang="ko", creator=s.get("creator"),
                      meta={"main_branch_id": s["id"], "explanationStyle": s.get("explanationStyle")},
                      source="main-branch", reel_id="main_" + s["id"])
        n += 1
    shutil.rmtree(tmp, ignore_errors=True)
    return n
