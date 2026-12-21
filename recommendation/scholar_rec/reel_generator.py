"""Reel generator for reels.py: the ScholarShorts video pipeline (backend/app, Claude + Manim + TTS/ASR).

    SR_REEL_GENERATOR=scholar_rec.reel_generator:submit
    SR_SS_URL=http://127.0.0.1:8000        # owner API (backend/app/api.py); its worker renders the videos
    SR_SS_TOKEN=<SS_API_TOKEN of the owner API>

Generation takes tens of minutes, so nothing here waits for it:
  submit(paper)  imports the paper into the pipeline (arXiv ID, or the PDF for other sources), queues a job
                 with the Claude preset SR_REEL_PRESET and returns {"job_id": ...} at once;
  poll(request)  is called by reels.sync_generation() (server thread every SR_REEL_SYNC_SEC, or
                 `python -m scholar_rec reels sync`) and maps the job state. A job whose video passed the
                 pipeline's validation is published (SR_REEL_AUTO_PUBLISH=1, otherwise by the owner in the
                 operations console); only then are the video, thumbnail and captions downloaded and
                 registered as a reel. Unvalidated or failed videos are never registered.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import requests

from . import config, paper_ids

log = logging.getLogger(__name__)
LLM_STAGES = ("understand", "storyboard", "visual_code", "visual_qa", "judge")
STATUS = {"queued": "pending", "running": "running", "needs_review": "review", "published": "done",
          "failed": "failed", "cancelled": "failed"}


class GenerationError(RuntimeError):
    pass


def _call(method: str, path: str, **kw):
    if not (config.SS_URL and config.SS_TOKEN):
        raise GenerationError("The video pipeline is not configured (SR_SS_URL, SR_SS_TOKEN).")
    kw.setdefault("timeout", 120)
    try:
        r = requests.request(method, config.SS_URL + path, headers={"X-SS-Token": config.SS_TOKEN,
                                                                     **kw.pop("headers", {})}, **kw)
    except requests.RequestException as e:
        raise GenerationError(f"The video pipeline API is unreachable ({type(e).__name__}).") from e
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:200]
        if isinstance(detail, dict) and detail.get("blockers"):
            detail = "not ready: " + "; ".join(detail["blockers"])
        raise GenerationError(f"{method} {path} → {r.status_code}: {str(detail)[:400]}")
    return r


def claude_preset(preset_id: str | None = None) -> dict:
    """The server's preset (models already mapped to the configured models). Every LLM stage must use a provider
    in SR_REEL_PROVIDERS: Claude only by default; add qwen to run a batch on a local Qwen server."""
    want = preset_id or config.REEL_PRESET
    presets = _call("GET", "/api/presets").json()
    p = next((x for x in presets if x.get("preset_id") == want), None)
    if p is None:
        raise GenerationError(f"preset {want} not offered by the video pipeline")
    other = [s for s in LLM_STAGES if p["models"][s]["provider"] not in config.REEL_PROVIDERS]
    if other:
        if config.REEL_PROVIDERS == ("anthropic",):
            raise GenerationError(f"preset {want} must use Claude for every LLM stage (not for: {', '.join(other)})")
        raise GenerationError(f"preset {want} uses a provider outside SR_REEL_PROVIDERS for: {', '.join(other)}")
    return p


def _import(paper: dict) -> str:
    """Make the paper known to the pipeline; returns its pipeline ID."""
    a = paper_ids.arxiv_id(paper["id"])
    if a:
        return _call("POST", "/api/papers/import", json={"arxiv": a}).json()["id"]
    url = paper_ids.pdf_url(paper)
    if not url or not paper_ids.allowed_url(url, config.PDF_HOSTS):
        raise GenerationError("Only arXiv papers or papers with a PDF on an allowed host (SR_PDF_HOSTS) can be generated.")
    try:
        pdf = requests.get(url, timeout=60, headers={"User-Agent": config.HTTP_UA})
        pdf.raise_for_status()
    except requests.RequestException as e:
        raise GenerationError(f"Could not download the paper PDF ({type(e).__name__}).") from e
    if not pdf.content.startswith(b"%PDF-"):
        raise GenerationError("The paper's PDF URL did not return a PDF.")
    return _call("POST", "/api/papers/upload", params={"source_url": url, "title": paper.get("title") or ""},
                 data=pdf.content, headers={"Content-Type": "application/pdf"}).json()["id"]


def submit(paper: dict) -> dict:
    """Queue a generation job for the paper and return at once."""
    preset = claude_preset()
    backend_id = _import(paper)
    job = _call("POST", f"/api/papers/{backend_id}/shorts", json={"preset": preset}).json()
    log.info("queued video job %s for %s (%s)", job["id"], paper["id"], preset["preset_id"])
    return {"job_id": job["id"], "backend_paper_id": backend_id, "preset_id": preset["preset_id"], "status": "pending"}


def _download(path: str, dst: Path) -> Path | None:
    r = requests.get(config.SS_URL + path, timeout=300, stream=True)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    with open(dst, "wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    return dst


def collect(job_id: str, work: Path) -> dict:
    """Files and metadata of a published job, as register_reel() arguments."""
    short = next((s for s in _call("GET", "/api/shorts").json() if s["id"] == job_id), None)
    if short is None:
        raise GenerationError(f"job {job_id} is not published")
    video = _download(f"/api/media/{job_id}/short.mp4", work / "short.mp4")
    if video is None:
        raise GenerationError(f"published job {job_id} has no video file")
    thumb = _download(f"/api/media/{job_id}/thumbnail.jpg", work / "thumbnail.jpg")
    srt = _download(f"/api/media/{job_id}/captions.srt", work / "captions.srt")
    preset = short.get("preset") or {}
    models = {s: (preset.get("models") or {}).get(s, {}).get("model") for s in LLM_STAGES}
    return {"video": str(video), "thumbnail": str(thumb) if thumb else None, "title": short.get("title"),
            "duration": short.get("duration"), "style": (preset.get("style") or {}).get("tone") or short.get("style"),
            "lang": (preset.get("style") or {}).get("language"), "creator": "ScholarShorts · Claude",
            "transcript": srt.read_text() if srt else None, "reel_id": "gen_" + job_id[:12],
            "meta": {"job_id": job_id, "backend_paper_id": short.get("paperId"), "preset_id": preset.get("preset_id"),
                     "models": models, "validation": short.get("validation"), "pipeline": "backend/pipeline v2"}}


def poll(request: dict) -> dict:
    """New state of a generation request: {"status", "stage", "progress", "error"} and, once published, "reel"."""
    job = _call("GET", f"/api/jobs/{request['job_id']}").json()
    status = STATUS.get(job["status"], "running")
    out = {"status": status, "stage": job.get("stage"), "progress": job.get("progress"),
           "error": job.get("error") if status == "failed" else None}
    if job["status"] == "needs_review" and config.REEL_AUTO_PUBLISH:
        try:  # the owner API refuses unless every required validation check passed
            _call("POST", f"/api/jobs/{job['id']}/publish")
            job["status"] = "published"
        except GenerationError as e:
            log.warning("job %s not published: %s", job["id"], e)
            return {**out, "status": "failed", "error": f"validation did not pass: {e}"}
    if job["status"] == "published":
        work = Path(tempfile.mkdtemp(prefix="reel_", dir=config.tmp_dir()))
        out.update(status="done", reel=collect(job["id"], work), workdir=str(work))
    return out


def published_jobs() -> list[dict]:
    """Every short published by the pipeline (for `reels import-jobs`)."""
    return _call("GET", "/api/shorts").json()
