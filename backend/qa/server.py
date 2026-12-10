"""Paper Q&A model service (runs on the GPU machine, next to the model weights).

    cd <repo>
    SS_QA_MODEL=/path/to/LLaDA2.1-mini PYTHONPATH=backend \\
        ENV/bin/python -m uvicorn qa.server:app --host 127.0.0.1 --port 8100

Environment: SS_QA_BACKEND (llada | hf, default llada), SS_QA_MODEL (weights directory),
SS_QA_PIPELINE (verified | grounded | plain), SS_QA_PAPERS (PDF directory, default .cache/papers).
The owner API (app.api) forwards POST /api/papers/{id}/questions here when SS_QA_URL is
set. Requests are answered one at a time; the model holds GPUs for as long as this runs,
so start it only inside a GPU reservation and stop it afterwards.
"""

import json
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = {p["id"] for p in json.loads((ROOT / "src/data/papers.json").read_text())}
state = {}
lock = threading.Lock()


@asynccontextmanager
async def lifespan(app):
    from . import models
    from .engine import QAEngine

    model = models.load(os.getenv("SS_QA_BACKEND", "llada"), os.environ["SS_QA_MODEL"])
    papers = Path(os.getenv("SS_QA_PAPERS", ROOT / ".cache/papers"))
    state["engine"] = QAEngine(model, papers, pipeline=os.getenv("SS_QA_PIPELINE", "verified"))
    yield
    state.clear()


app = FastAPI(title="ScholarShorts paper Q&A model", lifespan=lifespan)


class Ask(BaseModel):
    paper_id: str
    question: str = Field(min_length=1, max_length=2000)


@app.get("/health")
def health():
    e = state.get("engine")
    return {"ready": e is not None, "model": e.model.name if e else None,
            "family": e.model.family if e else None}


@app.post("/answer")
def answer(body: Ask):
    if body.paper_id not in LIBRARY:
        raise HTTPException(404, "Paper not in library")
    with lock:
        try:
            return state["engine"].answer(body.paper_id, body.question.strip())
        except FileNotFoundError as e:
            raise HTTPException(409, str(e))
