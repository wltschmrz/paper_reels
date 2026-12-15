"""Integration tests for the QA client and the video-pipeline reel generator (temporary DB, fake HTTP; no
network, GPU or paid API). Each test runs in a subprocess because config reads SR_* variables at import."""
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

REC = Path(__file__).resolve().parents[1]

COMMON = textwrap.dedent('''
    import json, os, sys, types
    from pathlib import Path
    import requests
    from scholar_rec import db, qa, reels, config
    db.init()
    db.upsert_papers([
        {"id": "arxiv:2610.20674", "source": "arxiv", "source_id": "2610.20674", "title": "Flow maps",
         "abstract": "We study flow maps.", "authors": ["A. Author"], "published": "2026-10-14",
         "pdf_url": "http://arxiv.org/pdf/2610.20674v2"},
        {"id": "arxiv:2501.00002", "source": "arxiv", "source_id": "2501.00002", "title": "Other",
         "abstract": "x", "authors": ["B"], "published": "2025-01-02"},
        {"id": "openreview:AbC", "source": "openreview", "source_id": "AbC", "title": "OR paper",
         "abstract": "y", "authors": ["C"], "published": "2026-01-01", "pdf_url": "https://evil.example/p.pdf"},
    ])
    with db.tx() as c:
        c.execute("INSERT INTO users (email, name, password_hash) VALUES ('user@x.org', 'U', 'x')")
        c.execute("INSERT INTO users (email, name, password_hash) VALUES ('Boss@x.org', 'B', 'x')")
    user = dict(db.get().execute("SELECT * FROM users WHERE email='user@x.org'").fetchone())
    boss = dict(db.get().execute("SELECT * FROM users WHERE email='Boss@x.org'").fetchone())
    paper = lambda pid: db.paper_row_to_dict(db.get().execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone())

    class Resp:
        def __init__(self, status=200, data=None, content=b""):
            self.status_code, self._data, self.content, self.text = status, data, content, json.dumps(data)
        def json(self):
            if self._data is None:
                raise ValueError("no json")
            return self._data
        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))
        def iter_content(self, n):
            yield self.content
''')

QA_SCRIPT = COMMON + textwrap.dedent('''
    from scholar_rec import qa_client
    calls = []
    mode = {"m": "ok"}
    def post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "body": json, "headers": headers, "timeout": timeout})
        m = mode["m"]
        if m == "timeout": raise requests.ReadTimeout("t")
        if m == "down": raise requests.ConnectionError("c")
        if m == "nopdf": return Resp(502, {"detail": "PDF download timed out after 60 s"})
        if m == "html": return Resp(500, None)
        return Resp(200, {"answer": " It is bounded (Theorem 4). ", "model": "LLaDA2.1-mini", "pipeline": "verified",
                          "seconds": 41.2, "attempts": [{"unverified": []}], "reader_context": ["reel"]})
    requests.post = post
    p = paper("arxiv:2610.20674")
    out = qa.ask(user["id"], p, "Is it bounded?")
    assert out["answer"] == "It is bounded (Theorem 4)." and out["connected"] and out["error"] is None
    assert out["meta"]["model"] == "LLaDA2.1-mini" and out["meta"]["sources"] == ["paper PDF"]
    b = calls[-1]["body"]
    assert calls[-1]["url"] == "http://qa.test/answer" and calls[-1]["headers"] == {"X-QA-Token": "qa-secret"}
    assert b["paper_id"] == "2610.20674" and b["pdf_url"] == "https://arxiv.org/pdf/2610.20674v2" and b["history"] == []
    # reel transcript, moment and the earlier turn reach the QA service
    r = reels.register_reel("2610.20674", str(Path(os.environ["SR_DATA_DIR"]) / "v.mp4"), title="Flow maps in 60 s",
                            transcript="1\\n00:00:00,000 --> 00:00:04,000\\nThe loss stays bounded\\n")
    out = qa.ask(user["id"], p, "What happens here?", reel=dict(db.get().execute("SELECT * FROM reels").fetchone()), t=2.0)
    b = calls[-1]["body"]
    assert b["context"]["reel"]["moment"] == {"t": 2.0, "label": "0:02", "narration": "The loss stays bounded"}
    assert b["context"]["reel"]["transcript"] == "The loss stays bounded"
    assert b["history"] == [{"question": "Is it bounded?", "answer": "It is bounded (Theorem 4)."}]
    assert out["meta"]["sources"] == ["paper PDF", "reel transcript"]
    # a paper from another source: QA key without ':' and its own PDF URL
    qa.ask(user["id"], paper("openreview:AbC"), "q")
    assert calls[-1]["body"]["paper_id"] == "openreview-AbC"
    # failures: stored unanswered with a readable error, retried by answer_pending
    for m, text in (("timeout", "did not answer within 30 s"), ("down", "unreachable"),
                    ("nopdf", "could not be downloaded (502: PDF download timed out"), ("html", "The QA model failed (500")):
        mode["m"] = m
        out = qa.ask(user["id"], p, "q-" + m)
        assert out["answer"] is None and text in out["error"], (m, out["error"])
        assert qa.history(user["id"], p["id"])[-1]["meta"]["error"] == out["error"]
    mode["m"] = "ok"
    assert qa.answer_pending() == 4
    assert all(h["answer"] for h in qa.history(user["id"], p["id"]))
    assert qa.history(user["id"], p["id"])[-1]["meta"]["model"] == "LLaDA2.1-mini"
    print("OK")
''')

GEN_SCRIPT = COMMON + textwrap.dedent('''
    from scholar_rec import reel_generator as G
    import shutil, threading
    VIDEO = Path(os.environ["SR_DATA_DIR"]) / "src_short.mp4"; VIDEO.write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42" + b"\\x00" * 64)
    jobs, shorts, seen = {}, {}, []
    PRESETS = [{"preset_id": "reference_quality_ko", "style": {"language": "ko", "tone": "calm_visual"},
                "models": {s: {"provider": "anthropic", "model": "claude-x"} for s in G.LLM_STAGES}},
               {"preset_id": "qwen_reference_ko", "models": {s: {"provider": "qwen", "model": "q"} for s in G.LLM_STAGES}}]
    state = {"validation_ok": True}
    def request(method, url, headers=None, json=None, params=None, data=None, timeout=None):
        path = url.replace("http://ss.test", "")
        seen.append((method, path))
        assert headers["X-SS-Token"] == "owner-secret"
        if path == "/api/presets": return Resp(200, PRESETS)
        if path == "/api/papers/import": return Resp(200, {"id": json["arxiv"]})
        if path.endswith("/shorts") and method == "POST":
            if path.split("/")[3] == "2501.00002": return Resp(409, {"detail": {"blockers": ["ANTHROPIC API key not configured"]}})
            jid = f"{len(jobs):032x}"
            jobs[jid] = {"id": jid, "paper_id": path.split("/")[3], "status": "queued", "stage": None, "progress": 0,
                         "error": None, "preset": json["preset"]}
            return Resp(202, jobs[jid])
        if path.startswith("/api/jobs/") and path.endswith("/publish"):
            jid = path.split("/")[3]
            if not state["validation_ok"]: return Resp(409, {"detail": "Validation incomplete or failed; cannot publish"})
            jobs[jid]["status"] = "published"
            shorts[jid] = {"id": jid, "paperId": jobs[jid]["paper_id"], "title": "Flow maps, briefly", "duration": 71.5,
                           "style": "calm_visual", "preset": jobs[jid]["preset"], "validation": "reviewed"}
            return Resp(200, shorts[jid])
        if path.startswith("/api/jobs/"): return Resp(200, jobs[path.split("/")[3]])
        if path == "/api/shorts": return Resp(200, list(shorts.values()))
        raise AssertionError(path)
    def get(url, timeout=None, stream=False, headers=None):
        path = url.replace("http://ss.test", "")
        name = path.rsplit("/", 1)[1]
        if path.startswith("/api/media/") and path.split("/")[3] in shorts:
            return Resp(200, None, {"short.mp4": VIDEO.read_bytes(), "thumbnail.jpg": b"\\xff\\xd8jpg",
                                    "captions.srt": b"1\\n00:00:00,000 --> 00:00:03,000\\nHello\\n"}[name])
        return Resp(404, None)
    requests.request, requests.get = request, get

    pid = "arxiv:2610.20674"
    assert reels.is_admin(boss) and not reels.is_admin(user)  # SR_ADMIN_EMAILS is case-insensitive
    # non-admins: request saved, nothing submitted
    assert reels.request_reel(pid, user)["status"] == "requested" and not jobs
    assert reels.request_status(pid)["status"] == "requested"
    # admin: one job, never twice while it is active
    out = reels.request_reel(pid, boss, background=False)
    assert out["status"] == "pending" and len(jobs) == 1, out
    assert reels.request_reel(pid, boss, background=False)["status"] == "pending" and len(jobs) == 1
    jid = next(iter(jobs))
    assert jobs[jid]["paper_id"] == "2610.20674" and ("POST", "/api/papers/import") in seen
    assert {m["model"] for m in jobs[jid]["preset"]["models"].values()} == {"claude-x"}
    row = reels.request_status(pid)
    assert row["job_id"] == jid and row["backend_paper_id"] == "2610.20674" and row["requested_by"] == boss["id"]
    # job states map to request states; no reel before the video is published
    for status, want in (("queued", "pending"), ("running", "running"), ("needs_review", "review")):
        jobs[jid].update(status=status, stage="visual_code", progress=0.4)
        assert reels.sync_generation() == {want: 1}
        assert reels.request_status(pid)["status"] == want and not reels.reels_for([pid])
    assert reels.request_status(pid)["stage"] == "visual_code" and reels.request_status(pid)["progress"] == 0.4
    # the owner publishes after review -> the reel is registered with its metadata
    request("POST", f"http://ss.test/api/jobs/{jid}/publish", headers={"X-SS-Token": "owner-secret"})
    assert reels.sync_generation() == {"done": 1}
    reel = reels.reels_for([pid])[pid][0]
    assert reel["id"] == "gen_" + jid[:12] and reel["title"] == "Flow maps, briefly" and reel["duration"] == 71.5
    assert reel["lang"] == "ko" and reel["style"] == "calm_visual" and reel["source"] == "generator"
    assert reel["meta"]["job_id"] == jid and reel["meta"]["models"]["judge"] == "claude-x" and reel["has_transcript"]
    assert reel["video_url"] == f"/media/reels/{reel['id']}.mp4" and reel["thumbnail_url"].endswith("_thumb.jpg")
    assert (config.REELS_DIR / f"{reel['id']}.mp4").read_bytes() == VIDEO.read_bytes()
    assert reels.transcript(reel["id"]) == "Hello"
    assert reels.request_status(pid)["status"] == "done" and not list(config.tmp_dir().iterdir())
    # a paper with a reel is not generated again
    n = len(jobs)
    assert reels.request_reel(pid, boss, background=False)["status"] == "exists" and len(jobs) == n
    # blocked by the pipeline (e.g. no Claude key) -> failed with the reason, no reel
    out = reels.request_reel("arxiv:2501.00002", boss, background=False)
    assert out["status"] == "failed" and "ANTHROPIC API key not configured" in out["error"]
    # PDFs are only fetched from allowed hosts
    out = reels.request_reel("openreview:AbC", boss, background=False)
    assert out["status"] == "failed" and "allowed host" in out["error"]
    # auto-publish refuses videos whose validation failed; they never become reels
    os.environ["SR_REEL_AUTO_PUBLISH"] = "1"; config.REEL_AUTO_PUBLISH = True
    with db.tx() as c:
        c.execute("DELETE FROM reel_requests WHERE paper_id='arxiv:2501.00002'")
    PRESETS[0]["models"]["judge"]["model"] = "claude-x"
    state["validation_ok"] = False
    db.upsert_papers([{"id": "arxiv:2502.00003", "source": "arxiv", "source_id": "2502.00003", "title": "Third",
                       "abstract": "z", "authors": ["D"], "published": "2025-02-03"}])
    assert reels.request_reel("arxiv:2502.00003", boss, background=False)["status"] == "pending"
    j2 = [j for j in jobs if jobs[j]["paper_id"] == "2502.00003"][0]
    jobs[j2]["status"] = "needs_review"
    reels.sync_generation()
    st = reels.request_status("arxiv:2502.00003")
    assert st["status"] == "failed" and "validation did not pass" in st["error"] and not reels.reels_for(["arxiv:2502.00003"])
    # a preset that is not Claude for every stage is refused
    config.REEL_PRESET = "qwen_reference_ko"
    try:
        G.claude_preset(); raise SystemExit("qwen preset accepted")
    except G.GenerationError as e:
        assert "must use Claude" in str(e)
    config.REEL_PROVIDERS = ("anthropic", "qwen")  # opt in to a local Qwen batch
    assert G.claude_preset()["preset_id"] == "qwen_reference_ko"
    config.REEL_PROVIDERS = ("anthropic",)
    config.REEL_PRESET = "reference_quality_ko"
    # bulk import of published jobs is idempotent
    shorts["f" * 32] = {"id": "f" * 32, "paperId": "2501.00002", "title": "Pre-generated", "duration": 60,
                        "preset": PRESETS[0], "validation": "reviewed"}
    res = reels.import_jobs()
    assert res["registered"] == ["gen_" + "f" * 12] and res["skipped"] == [jid], res
    assert reels.import_jobs()["registered"] == []
    from scholar_rec import paper_ids
    assert [paper_ids.from_backend(x) for x in ("2610.20674", "arxiv:2610.20674", "arXiv:2610.20674v3", "pdf-0123456789ab")] \
        == ["arxiv:2610.20674"] * 3 + [None]
    print("OK")
''')


def run(tmp_path, script, **env):
    data = tmp_path / "data"
    data.mkdir()
    e = {**os.environ, "SR_DATA_DIR": str(data), "PYTHONPATH": str(REC), **env}
    for k in ("SR_REEL_AUTO_PUBLISH", "SR_PDF_HOSTS"):
        e.pop(k, None)
    res = subprocess.run([sys.executable, "-c", script], cwd=REC, env=e, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr[-3000:]
    assert res.stdout.strip().endswith("OK")


def test_qa_client_context_errors_and_retry(tmp_path):
    run(tmp_path, QA_SCRIPT, SR_QA_BACKEND="scholar_rec.qa_client:answer", SR_QA_URL="http://qa.test/",
        SR_QA_TOKEN="qa-secret", SR_QA_TIMEOUT_SEC="30")


def test_reel_generation_jobs_admin_gate_and_registration(tmp_path):
    run(tmp_path, GEN_SCRIPT, SR_REEL_GENERATOR="scholar_rec.reel_generator:submit", SR_SS_URL="http://ss.test",
        SR_SS_TOKEN="owner-secret", SR_ADMIN_EMAILS="boss@x.org")


def test_migration_keeps_existing_rows(tmp_path):
    """An existing DB (recommendation branch schema) keeps its rows; new columns are added."""
    data = tmp_path / "data"
    data.mkdir()
    con = sqlite3.connect(data / "scholar_rec.sqlite3")
    con.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
            password_hash TEXT NOT NULL, created_at TEXT, onboarding_step TEXT DEFAULT 'seeds', email_days TEXT,
            email_enabled INTEGER DEFAULT 1, min_score INTEGER DEFAULT 0, max_papers INTEGER DEFAULT 100,
            is_synthetic INTEGER DEFAULT 0);
        INSERT INTO users (email, name, password_hash) VALUES ('old@x.org', 'Old', 'scrypt$1$2');
        CREATE TABLE reel_requests (paper_id TEXT PRIMARY KEY, user_id INTEGER, n_requests INTEGER DEFAULT 1,
            status TEXT DEFAULT 'queued', error TEXT, created_at TEXT, updated_at TEXT);
        INSERT INTO reel_requests (paper_id, user_id) VALUES ('arxiv:2610.20674', 1);
    """)
    con.commit()
    con.close()
    script = textwrap.dedent('''
        from scholar_rec import db, reels
        db.init(); db.init()  # idempotent
        u = dict(db.get().execute("SELECT * FROM users").fetchone())
        assert u["email"] == "old@x.org" and u["password_hash"] == "scrypt$1$2" and u["is_admin"] == 0
        r = reels.request_status("arxiv:2610.20674")
        assert r["status"] == "requested" and r["job_id"] is None and r["n_requests"] == 1
        print("OK")
    ''')
    e = {**os.environ, "SR_DATA_DIR": str(data), "PYTHONPATH": str(REC)}
    res = subprocess.run([sys.executable, "-c", script], cwd=REC, env=e, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr[-3000:]
