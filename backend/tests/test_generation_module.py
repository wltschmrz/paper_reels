"""Stage-by-stage tests for the Shorts generation module.

No network, no paid API, no generated-code execution: arXiv responses, Claude and TTS/ASR are
faked; FFmpeg runs for real on synthetic clips. Golden fixtures are only read.
"""

import json, shutil, subprocess
from pathlib import Path

import httpx
import numpy as np
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import api as api_module, db, papers, service, settings
from pipeline import diagnostics, runner
from pipeline.contracts import PaperDoc, Preset, Section, Storyboard
from pipeline.stages import compose, ingest, narration

GOLDEN = Path(__file__).parents[1] / "golden/flowmap_2610.20674"
SECRET = "sk-ant-unit-test-secret-0123456789"
ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")


@pytest.fixture
def data(tmp_path, monkeypatch):
    for mod in (db, service, settings):
        monkeypatch.setattr(mod, "DATA", tmp_path)
    return tmp_path


@pytest.fixture
def client(data, monkeypatch):
    monkeypatch.setattr(api_module, "API_TOKEN", "unit-test-token")
    return TestClient(api_module.app, headers={"x-ss-token": "unit-test-token"})


@pytest.fixture
def preset():
    return Preset.model_validate_json((GOLDEN / "preset.json").read_text())


def make_pdf(text_pages, title=""):
    doc = pymupdf.open()
    for text in text_pages:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontsize=9)
    if title:
        doc.set_metadata({"title": title, "author": "Ada Lovelace, Alan Turing"})
    return doc.tobytes()


BODY = ("We study flow maps for fast generative sampling. " * 30).strip()
PAGE1 = f"A Test Paper on Flow Maps\n\nAbstract\nWe propose a verbatim abstract sentence for testing.\n\n\n1 Introduction\n{BODY}"


def new_job(data, paper_id, preset, name="a" * 32):
    job = data / "jobs" / name
    job.mkdir(parents=True)
    (job / "preset.json").write_text(preset.model_dump_json())
    (job / "job.json").write_text(json.dumps(
        {"job_id": name, "paper_id": paper_id, "user_id": "owner", "preset_id": preset.preset_id}))
    return job


# ---------- 1. Ingest: arXiv ID / PDF ----------

@pytest.mark.parametrize("raw", ["2401.12345", "2401.12345v3", "arXiv:2401.12345", " https://arxiv.org/abs/2401.12345v3 ",
                                 "arxiv.org/pdf/2401.12345.pdf", "https://www.arxiv.org/pdf/2401.12345v2"])
def test_normalize_arxiv_id_accepts_common_forms(raw):
    assert ingest.normalize_arxiv_id(raw).split("v")[0] == "2401.12345"


@pytest.mark.parametrize("raw", ["", "1234", "https://evil.example/abs/2401.12345", "../2401.12345", "2401.12345; rm -rf /"])
def test_normalize_arxiv_id_rejects_other_input(raw):
    with pytest.raises(ValueError):
        ingest.normalize_arxiv_id(raw)


def test_ingest_pdf_extracts_pages_title_abstract_and_provenance(tmp_path):
    pdf = make_pdf([PAGE1, BODY], title="Flow Maps Test")
    paper = ingest.ingest_pdf(pdf, tmp_path, source_url="https://openreview.net/forum?id=abc")
    assert paper.paper_id.startswith("pdf-") and ingest.UPLOAD_ID.fullmatch(paper.paper_id)
    assert paper.title == "Flow Maps Test" and paper.authors == ["Ada Lovelace", "Alan Turing"]
    assert paper.abstract == "We propose a verbatim abstract sentence for testing."
    assert [s.page for s in paper.sections] == [1, 2]
    meta = ingest.source_meta(tmp_path / paper.paper_id)
    assert meta["source"] == "upload" and meta["url"] == "https://openreview.net/forum?id=abc"
    assert meta["titleSource"] == "pdf_metadata" and len(meta["sha256"]) == 64
    # Same bytes -> same ID, served from cache.
    assert ingest.ingest_pdf(pdf, tmp_path, source_url="https://x.org/p").paper_id == paper.paper_id


def test_ingest_pdf_rejects_missing_provenance_non_pdf_and_textless(tmp_path):
    pdf = make_pdf([PAGE1])
    with pytest.raises(ValueError, match="source_url"):
        ingest.ingest_pdf(pdf, tmp_path, source_url="")
    with pytest.raises(ValueError, match="not a PDF"):
        ingest.ingest_pdf(b"<html>", tmp_path, source_url="https://x.org/p")
    with pytest.raises(ValueError, match="no extractable text"):
        ingest.ingest_pdf(make_pdf([" "]), tmp_path, source_url="https://x.org/p")


ABS_HTML = """<html><head>
<meta name="citation_title" content="Imported Test Paper">
<meta name="citation_author" content="Doe, Jane"><meta name="citation_author" content="Roe, Rick">
<meta name="citation_date" content="2026/11/02">
<meta name="citation_pdf_url" content="https://arxiv.org/pdf/2611.00001v2">
</head><body><blockquote class="abstract">Abstract: A real abstract from the abs page.</blockquote></body></html>"""


@pytest.fixture
def fake_arxiv(monkeypatch):
    calls = []

    def fetch(url, limit=40_000_000):
        calls.append(url)
        if "/abs/2611.00001" in url:
            return ABS_HTML.encode()
        if "/pdf/2611.00001v2" in url:
            return make_pdf([PAGE1])
        if "/src/" in url:
            raise httpx.ConnectError("no source tarball")
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))

    monkeypatch.setattr(ingest, "fetch", fetch)
    return calls


def test_import_arxiv_via_api_registers_paper_then_generation_accepts_it(client, preset, fake_arxiv, monkeypatch, data):
    r = client.post("/api/papers/import", json={"arxiv": "https://arxiv.org/abs/2611.00001"})
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["id"] == "2611.00001" and rec["title"] == "Imported Test Paper"
    assert rec["authors"] == ["Doe, Jane", "Roe, Rick"] and rec["date"] == "2026-11-02"
    assert rec["url"] == "https://arxiv.org/abs/2611.00001v2" and rec["source"] == "arXiv"
    assert (data / "papers/2611.00001/paper.pdf").exists()
    assert [p["id"] for p in client.get("/api/papers").json()] == ["2611.00001"]
    # Re-import is served from cache (no further network).
    n = len(fake_arxiv)
    client.post("/api/papers/import", json={"arxiv": "2611.00001"})
    assert len(fake_arxiv) == n
    monkeypatch.setattr(service, "readiness", lambda p=None: [])
    assert client.post("/api/papers/2611.00001/shorts", json={"preset": preset.model_dump()}).status_code == 202
    assert client.post("/api/papers/2699.99999/shorts", json={"preset": preset.model_dump()}).status_code == 404


def test_import_errors_are_reported_not_500(client, fake_arxiv):
    assert client.post("/api/papers/import", json={"arxiv": "2699.99999"}).status_code == 404
    assert client.post("/api/papers/import", json={"arxiv": "not an id"}).status_code == 422
    # Catalogue papers are not duplicated into the registry.
    r = client.post("/api/papers/import", json={"arxiv": "2610.20674"}).json()
    assert r["catalogue"] is True and client.get("/api/papers").json() == []


def test_upload_pdf_requires_provenance_and_registers(client, preset, monkeypatch):
    pdf = make_pdf([PAGE1, BODY])
    assert client.post("/api/papers/upload", content=pdf).status_code == 422
    r = client.post("/api/papers/upload", params={"source_url": "https://example.org/paper.pdf", "title": "My Upload"},
                    content=pdf, headers={"content-type": "application/pdf"})
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["title"] == "My Upload" and rec["provenance"]["titleSource"] == "user"
    monkeypatch.setattr(service, "readiness", lambda p=None: [])
    assert client.post(f"/api/papers/{rec['id']}/shorts", json={"preset": preset.model_dump()}).status_code == 202


def test_ingest_stage_uses_uploaded_cache_without_network(data, preset, monkeypatch):
    monkeypatch.setattr(ingest, "fetch", lambda *a, **k: pytest.fail("network used"))
    rec = papers.import_pdf(make_pdf([PAGE1]), source_url="https://example.org/p.pdf")
    job = new_job(data, rec["id"], preset)
    state = runner.run(job, {}, on_progress=lambda e: None, until="ingest")
    assert state.error is None
    assert PaperDoc.model_validate_json((job / "paper.json").read_text()).paper_id == rec["id"]


def test_ingest_stage_missing_upload_writes_diagnostics(data, preset):
    job = new_job(data, "pdf-000000000000", preset)
    state = runner.run(job, {}, on_progress=lambda e: None, until="ingest")
    assert state.status == "failed"
    err = json.loads((job / "error.json").read_text())
    assert err["stage"] == "ingest" and err["category"] == "source_parse" and "re-import" in err["message"]


# ---------- 2. Claude analysis -> facts + storyboard (faked provider) ----------

class FakeLLM:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def complete(self, system, user, images=None, max_tokens=8000):
        self.calls.append(user)
        return self.replies.pop(0), {"input_tokens": 100, "output_tokens": 50}


def quoted_facts():
    """Golden facts plus a synthetic verbatim quote per fact (golden has none) for the quote gate."""
    facts = json.loads((GOLDEN / "facts.json").read_text())
    for f in facts["facts"]:
        f["source"]["quote"] = f"Evidence sentence for {f['id']}."
    return facts


def golden_paper():
    facts = quoted_facts()
    text = "\n".join(f["source"]["quote"] for f in facts["facts"])
    return PaperDoc(paper_id=facts["paper_id"], source_kind="pdf", title="Flow Map", authors=[], abstract="",
                    sections=[Section(id="page-1", title="Page 1", text=text, page=1)])


def test_understand_and_storyboard_stages_with_fake_claude(data, preset, monkeypatch):
    job = new_job(data, "2610.20674", preset)
    (job / "paper.json").write_text(golden_paper().model_dump_json())
    fakes = {
        "understand": FakeLLM(["not json", json.dumps(quoted_facts())]),
        "storyboard": FakeLLM([(GOLDEN / "storyboard.json").read_text()]),
    }
    monkeypatch.setattr(runner.Ctx, "llm", lambda self, stage, choice: fakes[stage])
    state = runner.run(job, {"anthropic": SECRET}, on_progress=lambda e: None, until="storyboard")
    assert state.error is None, state.error
    assert len(fakes["understand"].calls) == 2 and "INVALID" in fakes["understand"].calls[1]  # repair loop
    sb = Storyboard.model_validate_json((job / "storyboard.json").read_text())
    assert [s.scene_id for s in sb.scenes] == [f"S{i}" for i in range(1, 9)]
    usage = json.loads((job / "job.json").read_text())["usage"]
    assert [u["stage"] for u in usage] == ["understand", "understand", "storyboard"]
    assert not (job / "narration.json").exists()  # stopped after storyboard


def test_invalid_llm_output_fails_with_reason_and_redacted_secret(data, preset, monkeypatch):
    job = new_job(data, "2610.20674", preset)
    (job / "paper.json").write_text(golden_paper().model_dump_json())
    bad = FakeLLM([f"oops {SECRET}"] * 3)
    monkeypatch.setattr(runner.Ctx, "llm", lambda self, stage, choice: bad)
    state = runner.run(job, {"anthropic": SECRET}, on_progress=lambda e: None, until="understand")
    assert state.status == "failed" and "llm_output_invalid" in state.error
    err = (job / "error.json").read_text()
    assert SECRET not in err and SECRET not in state.error
    assert json.loads(err)["category"] == "llm_output_invalid"


# ---------- 3. Storyboard -> Manim code (faked provider, static lint only) ----------

def visual_job(data, preset):
    job = new_job(data, "2610.20674", preset)
    for f in ("facts.json", "storyboard.json"):
        shutil.copy(GOLDEN / f, job / f)
    sb = Storyboard.model_validate_json((GOLDEN / "storyboard.json").read_text())
    (job / "narration.json").write_text(json.dumps(
        {"lines": {ln.line_id: {"duration_sec": 2.0} for ln in sb.all_lines()}}))
    return job, sb


def test_visual_code_stage_writes_lint_clean_scenes(data, preset, monkeypatch):
    monkeypatch.setattr(runner, "SCENE_WORKERS", 1)  # FakeLLM answers in call order
    job, sb = visual_job(data, preset)
    codes = [f"```python\n{(GOLDEN / 'scenes' / f'{s.scene_id}.py').read_text()}```" for s in sb.scenes]
    fake = FakeLLM(codes)
    monkeypatch.setattr(runner.Ctx, "llm", lambda self, stage, choice: fake)
    ctx = runner.Ctx(job, {}, lambda e: None)
    runner.stage_visual_code(ctx)
    assert runner.done(ctx, "visual_code")
    assert (job / "scenes/S4.py").read_text() == (GOLDEN / "scenes/S4.py").read_text()


def test_visual_code_writes_scenes_in_parallel(data, preset, monkeypatch):
    import re, threading, time
    job, sb = visual_job(data, preset)
    code = {s.scene_id: (GOLDEN / "scenes" / f"{s.scene_id}.py").read_text() for s in sb.scenes}
    active, peak, lock = [0], [0], threading.Lock()

    class SceneLLM:
        def complete(self, system, user, images=None, max_tokens=8000):
            with lock:
                active[0] += 1; peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            sid = re.search(r'"scene_id": ?"(S\d+)"', user).group(1)
            return f"```python\n{code[sid]}```", {"input_tokens": 10, "output_tokens": 5}

    monkeypatch.setattr(runner, "SCENE_WORKERS", 4)
    monkeypatch.setattr(runner.Ctx, "llm", lambda self, stage, choice: SceneLLM())
    ctx = runner.Ctx(job, {}, lambda e: None)
    runner.stage_visual_code(ctx)
    assert runner.done(ctx, "visual_code") and peak[0] > 1
    assert all((job / "scenes" / f"{sid}.py").read_text() == c for sid, c in code.items())
    usage = json.loads((job / "job.json").read_text())["usage"]
    assert len(usage) == len(code)  # every parallel call charged once, job.json stays valid


def test_visual_code_rejects_unsafe_code_and_reports_lint(data, preset, monkeypatch):
    monkeypatch.setattr(runner, "SCENE_WORKERS", 1)
    job, _ = visual_job(data, preset)
    fake = FakeLLM(["import os\nos.system('curl x')"] * 3)
    monkeypatch.setattr(runner.Ctx, "llm", lambda self, stage, choice: fake)
    with pytest.raises(RuntimeError, match="lint failed") as info:
        runner.stage_visual_code(runner.Ctx(job, {}, lambda e: None))
    assert len(fake.calls) == 3 and "LINT ERRORS" in fake.calls[-1]  # lint feedback loop
    assert diagnostics.failure_report("visual_code", info.value)["category"] == "visual_code_lint"


# ---------- 4. TTS + FFmpeg composition ----------

class FakeTTS:
    def synth(self, text, lang):
        sr = 24000
        t = np.arange(int(sr * 0.4)) / sr
        return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr


class FakeASR:
    last = ""

    def transcribe(self, samples, sr, lang):
        return self.last


@ffmpeg
def test_narration_stage_with_fake_tts_writes_audio_and_track(data, preset, monkeypatch):
    job, sb = visual_job(data, preset)
    (job / "narration.json").unlink()
    asr = FakeASR()
    tts = FakeTTS()
    orig = tts.synth

    def synth(text, lang):
        asr.last = text  # perfect ASR echo
        return orig(text, lang)

    tts.synth = synth
    monkeypatch.setattr(narration, "get_tts", lambda c: tts)
    monkeypatch.setattr(narration, "get_asr", lambda c: asr)
    track, usage = narration.run(job)
    assert set(track.lines) == {ln.line_id for ln in sb.all_lines()}
    first = next(iter(track.lines.values()))
    assert first.asr_similarity == 1.0 and (job / first.path).exists() and first.duration_sec > 0.2
    assert usage.characters > 0


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


def composed_job(data, preset, name="b" * 32):
    job, sb = visual_job(data, preset)
    if name != job.name:
        job = job.rename(job.parent / name)
    (job / "render/final").mkdir(parents=True)
    for s in sb.scenes:
        ff("-f", "lavfi", "-i", "color=c=black:s=108x192:d=1:r=30", "-f", "lavfi", "-i", "sine=f=330:d=1",
           "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(job / "render/final" / f"{s.scene_id}.mp4"))
        tl = [{"line_id": ln.line_id, "start": 0.1 * i, "end": 0.1 * i + 0.1, "subtitle": ln.subtitle, "claims": ln.claims}
              for i, ln in enumerate(s.lines)]
        (job / "render" / f"report_{s.scene_id}.json").write_text(json.dumps({"timeline": tl}))
    return job, sb


@ffmpeg
def test_compose_produces_mp4_captions_thumbnail_and_timeline(data, preset):
    job, sb = composed_job(data, preset)
    result = compose.run(job)
    assert 7.5 < result["duration_sec"] < 8.6
    for f in ("short.mp4", "captions.srt", "thumbnail.jpg", "claims_timeline.json"):
        assert (job / "out" / f).exists(), f
    timeline = json.loads((job / "out/claims_timeline.json").read_text())
    assert len(timeline) == len(list(sb.all_lines())) and timeline[-1]["start"] >= 7


@ffmpeg
def test_compose_failure_reports_ffmpeg_stderr(data, preset):
    job, _ = composed_job(data, preset)
    (job / "render/final/S3.mp4").write_bytes(b"not a video")
    with pytest.raises(subprocess.CalledProcessError) as info:
        compose.run(job)
    report = diagnostics.failure_report("compose", info.value)
    assert report["category"] == "compose" and "stderr tail" in report["message"]


# ---------- 5. Publish -> frontend-playable MP4 + diagnostics API ----------

@ffmpeg
def test_published_short_is_served_to_frontend(client, data, preset):
    row = db.create("2610.20674", preset.model_dump())
    jid = row["id"]
    job, _ = composed_job(data, preset, name=jid)
    compose.run(job)
    db.update(jid, status="needs_review")
    (job / "out/validation.json").write_text(json.dumps({"checks": [
        {"name": n, "passed": True, "detail": ""}
        for n in ("claims_judged", "layout_qa", "no_overrun", "narration_intelligible")]}))
    assert client.get(f"/api/jobs/{jid}/preview/short.mp4").status_code == 200
    short = client.post(f"/api/jobs/{jid}/publish", json={}).json()
    assert short["videoUrl"] == f"/api/media/{jid}/short.mp4" and short["paperId"] == "arxiv:2610.20674"
    assert any(s["id"] == jid for s in client.get("/api/shorts").json())
    media = client.get(short["videoUrl"])
    assert media.status_code == 200 and media.headers["content-type"] == "video/mp4"


def test_diagnostics_endpoint_returns_redacted_error_and_log(client, data, preset, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    jid = db.create("2610.20674", preset.model_dump())["id"]
    job = service.job_dir(jid)
    job.mkdir(parents=True)
    try:
        raise PermissionError("no API key for provider anthropic (stage understand)")
    except PermissionError as e:
        diagnostics.write_failure(job, diagnostics.failure_report("understand", e, [SECRET]))
    (job / "worker.log").write_text(f"line 1\nleaked {SECRET}\n")
    db.update(jid, status="failed", error="understand: missing key")
    r = client.get(f"/api/jobs/{jid}/diagnostics")
    assert r.status_code == 200
    body = r.json()
    assert body["error"]["category"] == "config" and body["status"] == "failed"
    assert body["artifacts"]["ingest"] is False
    assert SECRET not in r.text and "[REDACTED]" in body["log_tail"]


def test_failure_categories_cover_render_and_renderer():
    assert diagnostics.failure_report("final_render", RuntimeError("final render failed for scenes ['S1']"))["category"] == "render"
    assert diagnostics.failure_report("preview_qa", TimeoutError("Windows renderer did not return"))["category"] == "renderer_unavailable"
    assert diagnostics.failure_report("understand", ValueError("Paper exceeds single-pass budget"))["category"] == "paper_too_large"


# ---------- CLI ----------

def test_cli_import_only_and_paid_confirmation(data, tmp_path, capsys):
    from tools import generate_short

    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(make_pdf([PAGE1]))
    args = ["--pdf", str(pdf), "--source-url", "https://example.org/p.pdf"]
    assert generate_short.main([*args, "--import-only"]) == 0
    assert '"source": "upload"' in capsys.readouterr().out
    with pytest.raises(SystemExit, match="--yes"):
        generate_short.main([*args, "--until", "storyboard"])
    with pytest.raises(SystemExit, match="Unknown preset"):
        generate_short.main([*args, "--preset", "nope", "--yes"])


def test_cli_ingest_probe_is_free_and_isolated(data, tmp_path):
    from tools import generate_short

    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(make_pdf([PAGE1]))
    assert generate_short.main(["--pdf", str(pdf), "--source-url", "https://example.org/p.pdf", "--until", "ingest"]) == 0
    probes = list((data / "probes").iterdir())
    assert len(probes) == 1 and (probes[0] / "paper.json").exists()
    assert db.all_jobs() == []  # probes never enter the publishable queue
