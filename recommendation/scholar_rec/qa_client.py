"""QA backend for qa.py: the LLaDA paper Q&A model service (backend/qa/server.py).

    SR_QA_BACKEND=scholar_rec.qa_client:answer
    SR_QA_URL=http://127.0.0.1:8100        # the GPU machine (directly or through an SSH tunnel)

The service reads the whole paper from its PDF (downloaded once from the paper's PDF URL), keeps
the paper's KV cache for follow-up questions, verifies numbers and section pointers against the
paper and returns the answer. This module adds the reel the user is watching (title, transcript,
the moment they paused at) and the earlier turns, and turns failures into readable errors.
"""
from __future__ import annotations

import logging

import requests

from . import config, paper_ids

log = logging.getLogger(__name__)


class QAError(RuntimeError):
    """Shown to the user (qa.ask stores the question so it can be answered later)."""


def _detail(r: requests.Response) -> str:
    try:
        d = r.json().get("detail")
        return d if isinstance(d, str) else str(d)
    except ValueError:
        return r.text[:200]


def answer(question: str, context: dict, history: list[dict]) -> dict:
    if not config.QA_URL:
        raise QAError("The QA model server is not configured (SR_QA_URL).")
    body = {
        "paper_id": paper_ids.backend_key(context["id"]),
        "question": question,
        "pdf_url": paper_ids.pdf_url(context),
        "context": {"title": context.get("title"), "reel": context.get("reel")},
        "history": [{"question": h["question"], "answer": h["answer"]} for h in history[-6:] if h.get("answer")],
    }
    headers = {"X-QA-Token": config.QA_TOKEN} if config.QA_TOKEN else {}
    try:
        r = requests.post(config.QA_URL + "/answer", json=body, headers=headers, timeout=(5, config.QA_TIMEOUT_S))
    except requests.Timeout as e:
        raise QAError(f"The QA model did not answer within {config.QA_TIMEOUT_S:.0f} s.") from e
    except requests.ConnectionError as e:
        raise QAError("The QA model server is unreachable.") from e
    if r.status_code != 200:
        msg = {404: "The paper's PDF is not available", 422: "The paper's PDF could not be used",
               502: "The paper's PDF could not be downloaded", 503: "The QA model is not loaded",
               401: "The QA model server refused the request"}.get(r.status_code, "The QA model failed")
        log.warning("QA service %s: %s", r.status_code, _detail(r))
        raise QAError(f"{msg} ({r.status_code}: {_detail(r)[:160]}).")
    d = r.json()
    if not (d.get("answer") or "").strip():
        raise QAError("The QA model returned an empty answer.")
    return {"answer": d["answer"].strip(), "model": d.get("model"), "model_family": d.get("model_family"),
            "pipeline": d.get("pipeline"), "seconds": d.get("seconds"), "pages_in_context": d.get("pages_in_context"),
            "reader_context": d.get("reader_context"),
            "unverified_removed": bool((d.get("attempts") or [{}])[-1].get("unverified")),
            "sources": ["paper PDF"] + (["reel transcript"] if (context.get("reel") or {}).get("transcript") else [])}
