"""Question answering about a paper and its reel: the integration point for the QA model.

The QA model is built by another team. This module owns the contract, the stored conversation and the
context the model gets; the model itself is plugged in with

    SR_QA_BACKEND="package.module:function"

The function is called as  fn(question: str, context: dict, history: list[dict]) -> str | dict
  * context  = build_context(paper, reel, t): title, authors, abstract, field/subfield/sub-subfield, keywords,
               method, key sentence, venue/date, URLs (abs/pdf) and, if a reel is selected, its title, style
               and transcript; if the user asked about a moment of the reel, context["reel"]["moment"] =
               {"t": seconds, "label": "m:ss", "narration": captions around t (if the reel has SRT timings)}.
               Fetching the full text (PDF) or video frames is up to the backend.
  * history  = earlier turns of this user on this paper: [{"question": ..., "answer": ...}, ...]
  * return   either the answer text or {"answer": str, "sources": [...], **anything} (stored as meta).

Without a backend the question is stored and the user sees that answers will arrive once the model is
connected (answers can be filled in later with `answer_pending()`). If the backend fails (server down,
timeout, PDF not available) the question is stored too, with meta["error"] = a message for the user, and
`answer_pending()` retries it.

The LLaDA paper Q&A service (backend/qa/server.py) is connected with
SR_QA_BACKEND=scholar_rec.qa_client:answer and SR_QA_URL.
"""
from __future__ import annotations

import importlib
import json
import logging
import os

from . import db, reels

log = logging.getLogger(__name__)
NOT_CONNECTED = "not-connected"


def _backend():
    spec = os.environ.get("SR_QA_BACKEND", "")
    if not spec:
        return None
    mod, fn = spec.split(":")
    return getattr(importlib.import_module(mod), fn)


def backend_name() -> str:
    return os.environ.get("SR_QA_BACKEND") or NOT_CONNECTED


def fmt_t(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def build_context(paper: dict, reel: dict | None = None, t: float | None = None) -> dict:
    ctx = {k: paper.get(k) for k in ("id", "title", "authors", "abstract", "field", "subfield", "sub_subfield",
                                     "keywords", "method", "key_sentence", "venue", "published", "url", "pdf_url",
                                     "primary_category", "categories")}
    if reel:
        ctx["reel"] = {"id": reel["id"], "title": reel.get("title"), "style": reel.get("style"),
                       "lang": reel.get("lang"), "duration": reel.get("duration"),
                       "transcript": reels.transcript(reel["id"])}
        if t is not None:  # the question is about this moment of the reel
            ctx["reel"]["moment"] = {"t": round(t, 1), "label": fmt_t(t),
                                     "narration": reels.transcript_window(reel["id"], t)}
    return ctx


def history(user_id: int, paper_id: str) -> list[dict]:
    rows = db.get().execute("SELECT id, reel_id, t_sec, question, answer, backend, meta, created_at FROM qa_messages "
                            "WHERE user_id=? AND paper_id=? ORDER BY id", (user_id, paper_id)).fetchall()
    return [{**dict(r), "meta": json.loads(r["meta"] or "{}")} for r in rows]


def clear(user_id: int, paper_id: str, message_id: int | None = None) -> int:
    """Delete this user's questions and answers on a paper (or one of them); returns how many."""
    with db.tx() as c:
        if message_id is None:
            return c.execute("DELETE FROM qa_messages WHERE user_id=? AND paper_id=?", (user_id, paper_id)).rowcount
        return c.execute("DELETE FROM qa_messages WHERE user_id=? AND paper_id=? AND id=?",
                         (user_id, paper_id, message_id)).rowcount


def ask(user_id: int, paper: dict, question: str, reel: dict | None = None, t: float | None = None) -> dict:
    fn = _backend()
    prev = [{"question": h["question"], "answer": h["answer"], "t": h["t_sec"]}
            for h in history(user_id, paper["id"]) if h["answer"]]
    t = t if reel is not None else None
    answer, meta = None, {}
    if fn is not None:
        try:
            out = fn(question, build_context(paper, reel, t), prev)
            if isinstance(out, dict):
                answer, meta = out.get("answer"), {k: v for k, v in out.items() if k != "answer"}
            else:
                answer = str(out)
        except Exception as e:
            log.exception("QA backend failed")
            msg = str(e) if type(e).__name__ == "QAError" else "The QA model failed; the question is saved and will be retried."
            meta = {"error": msg[:300]}
    with db.tx() as c:
        cur = c.execute("INSERT INTO qa_messages (user_id, paper_id, reel_id, t_sec, question, answer, backend, meta) "
                        "VALUES (?,?,?,?,?,?,?,?)", (user_id, paper["id"], reel["id"] if reel else None, t, question,
                                                     answer, backend_name(), json.dumps(meta, ensure_ascii=False)))
        mid = cur.lastrowid
    return {"id": mid, "question": question, "answer": answer, "t_sec": t, "backend": backend_name(), "meta": meta,
            "connected": fn is not None, "error": meta.get("error") if answer is None else None}


def answer_pending(limit: int = 100) -> int:
    """Answer questions that were asked before a backend was connected."""
    fn = _backend()
    if fn is None:
        return 0
    rows = db.get().execute("SELECT * FROM qa_messages WHERE answer IS NULL ORDER BY id LIMIT ?", (limit,)).fetchall()
    n = 0
    for r in rows:
        p = db.get().execute("SELECT * FROM papers WHERE id=?", (r["paper_id"],)).fetchone()
        reel = db.get().execute("SELECT * FROM reels WHERE id=?", (r["reel_id"],)).fetchone() if r["reel_id"] else None
        if not p:
            continue
        try:
            out = fn(r["question"], build_context(db.paper_row_to_dict(p), dict(reel) if reel else None, r["t_sec"]), [])
            ans, meta = (out.get("answer"), {k: v for k, v in out.items() if k != "answer"}) if isinstance(out, dict) \
                else (str(out), {})
        except Exception:
            log.exception("QA backend failed")
            continue
        with db.tx() as c:
            c.execute("UPDATE qa_messages SET answer=?, backend=?, meta=? WHERE id=?",
                      (ans, backend_name(), json.dumps(meta, ensure_ascii=False), r["id"]))
        n += 1
    return n
