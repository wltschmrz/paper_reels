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
`reel_requests`. If SR_REEL_GENERATOR="package.module:function" is set, that function is called in a
background thread as  fn(paper: dict) -> dict(video=..., **fields)  and its result is registered.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import re
import shutil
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
def _generator():
    spec = os.environ.get("SR_REEL_GENERATOR", "")
    if not spec:
        return None
    mod, fn = spec.split(":")
    return getattr(importlib.import_module(mod), fn)


def request_reel(paper_id: str, user_id: int | None) -> dict:
    with db.tx() as c:
        c.execute("INSERT INTO reel_requests (paper_id, user_id) VALUES (?,?) ON CONFLICT(paper_id) DO UPDATE "
                  "SET n_requests=n_requests+1, updated_at=datetime('now')", (paper_id, user_id))
    gen = _generator()
    if gen is None:
        return {"status": "queued", "generator": None,
                "message": "Reel generation is not connected yet; the request is saved for the reel pipeline."}

    def run():
        paper = db.paper_row_to_dict(db.get().execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone())
        try:
            with db.tx() as c:
                c.execute("UPDATE reel_requests SET status='running', updated_at=datetime('now') WHERE paper_id=?", (paper_id,))
            res = dict(gen(paper))
            register_reel(paper_id, res.pop("video"), source="generator", **res)
        except Exception as e:
            log.exception("reel generation failed for %s", paper_id)
            with db.tx() as c:
                c.execute("UPDATE reel_requests SET status='failed', error=?, updated_at=datetime('now') WHERE paper_id=?",
                          (str(e)[:500], paper_id))

    threading.Thread(target=run, daemon=True).start()
    return {"status": "running", "generator": os.environ["SR_REEL_GENERATOR"]}


def request_status(paper_id: str) -> dict | None:
    r = db.get().execute("SELECT * FROM reel_requests WHERE paper_id=?", (paper_id,)).fetchone()
    return dict(r) if r else None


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
