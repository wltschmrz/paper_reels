"""Paper Q&A model service (runs on the GPU machine, next to the model weights).

    cd <repo>
    SS_QA_MODEL=/path/to/LLaDA2.1-mini PYTHONPATH=backend \\
        ENV/bin/python -m uvicorn qa.server:app --host 127.0.0.1 --port 8100

Environment: SS_QA_BACKEND (llada | hf, default llada), SS_QA_MODEL (weights directory),
SS_QA_PIPELINE (verified | grounded | plain), SS_QA_PAPERS (PDF directory, default .cache/papers),
SS_QA_PDF_HOSTS (hosts PDFs may be downloaded from), SS_QA_TOKEN (optional shared secret that
callers send as X-QA-Token).

Callers: the recommendation server (recommendation/scholar_rec/qa_client.py, SR_QA_BACKEND) and
the owner API (POST /api/papers/{id}/questions, SS_QA_URL). Any paper can be asked about: its PDF
is read from SS_QA_PAPERS/<paper_id>.pdf or, if missing, downloaded once from `pdf_url`.
Requests are answered one at a time; the model holds GPUs for as long as this runs, so start it
only inside a GPU reservation and stop it afterwards.
"""

import os
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from . import fetch

ROOT = Path(__file__).resolve().parents[2]
state = {}
lock = threading.Lock()


def papers_dir() -> Path:
    return Path(os.getenv("SS_QA_PAPERS", ROOT / ".cache/papers"))


@asynccontextmanager
async def lifespan(app):
    from . import models
    from .engine import QAEngine

    model = models.load(os.getenv("SS_QA_BACKEND", "llada"), os.environ["SS_QA_MODEL"])
    state["engine"] = QAEngine(model, papers_dir(), pipeline=os.getenv("SS_QA_PIPELINE", "verified"),
                               reserve_tokens=int(os.getenv("SS_QA_RESERVE_TOKENS", 3500)))
    yield
    state.clear()


app = FastAPI(title="ScholarShorts paper Q&A model", lifespan=lifespan)


def caller(x_qa_token: str = Header(default="")):
    token = os.getenv("SS_QA_TOKEN", "")
    if token and not secrets.compare_digest(token, x_qa_token):
        raise HTTPException(401, "X-QA-Token required")


class Turn(BaseModel):
    question: str = Field(max_length=2000)
    answer: str | None = Field(default=None, max_length=4000)


class Ask(BaseModel):
    paper_id: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=2000)
    pdf_url: str | None = Field(default=None, max_length=500)
    # Optional reader context from the recommendation app: the reel being watched (title, transcript,
    # moment) and earlier turns. It is placed after the paper, so the paper's KV cache is unaffected.
    context: dict | None = None
    history: list[Turn] = Field(default_factory=list, max_length=20)


def gpu_status(model=None) -> dict:
    """Where the model's weights live and how much GPU memory this process holds (to confirm GPU use)."""
    try:
        import torch
    except ImportError:
        return {"cuda": False}
    out = {"cuda": torch.cuda.is_available(), "devices": []}
    for i in range(torch.cuda.device_count() if out["cuda"] else 0):
        free, total = torch.cuda.mem_get_info(i)
        out["devices"].append({"index": i, "name": torch.cuda.get_device_name(i),
                               "allocated_gb": round(torch.cuda.memory_allocated(i) / 2**30, 2),
                               "used_gb": round((total - free) / 2**30, 2), "total_gb": round(total / 2**30, 2)})
    hf = getattr(getattr(model, "model", None), "hf_device_map", None)
    if hf:
        out["weights_on"] = sorted({str(d) for d in hf.values()})
    return out


@app.get("/health")
def health():
    e = state.get("engine")
    return {"ready": e is not None, "model": e.model.name if e else None,
            "family": e.model.family if e else None, "pipeline": e.pipeline if e else None,
            "gpu": gpu_status(e.model if e else None)}


@app.post("/answer", dependencies=[Depends(caller)])
def answer(body: Ask):
    engine = state.get("engine")
    if engine is None:
        raise HTTPException(503, "Q&A model is not loaded")
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Empty question")
    try:
        fetch.ensure_pdf(papers_dir(), body.paper_id, body.pdf_url)
    except fetch.PaperUnavailable as e:
        raise HTTPException(404, str(e))
    except fetch.NotAPdf as e:
        raise HTTPException(422, str(e))
    except fetch.FetchFailed as e:
        raise HTTPException(502, str(e))
    with lock:
        try:
            return engine.answer(body.paper_id, question, context=body.context,
                                 history=[t.model_dump() for t in body.history])
        except FileNotFoundError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:  # unreadable PDF (no text)
            raise HTTPException(422, f"Could not read the paper: {e}")
