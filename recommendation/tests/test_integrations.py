"""Contract tests for the reel / QA integration points (temporary DB, no network, no GPU)."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

REC = Path(__file__).resolve().parents[1]

SCRIPT = textwrap.dedent('''
    import json, os, sys
    from pathlib import Path
    from scholar_rec import db, qa, reels
    db.init()
    db.upsert_papers([{"id": "arxiv:2610.20674", "source": "arxiv", "source_id": "2610.20674", "title": "Flow maps",
                       "abstract": "We study flow maps.", "authors": ["A. Author"], "published": "2026-10-14"}])
    with db.tx() as c:
        c.execute("INSERT INTO users (email, name, password_hash) VALUES ('t@example.com', 'T', 'x')")
    uid = db.get().execute("SELECT id FROM users").fetchone()[0]
    video = Path(os.environ["SR_DATA_DIR"]) / "clip.mp4"; video.write_bytes(b"\\x00" * 16)
    r = reels.register_reel("2610.20674", str(video), title="Flow maps in 60 s",
                            transcript="1\\n00:00:00,000 --> 00:00:02,000\\nHello flow maps\\n")
    assert r["paper_id"] == "arxiv:2610.20674" and r["video_url"].startswith("/media/reels/") and r["has_transcript"]
    assert reels.transcript(r["id"]) == "Hello flow maps"
    assert list(reels.reels_for(["arxiv:2610.20674"])) == ["arxiv:2610.20674"]
    paper = db.paper_row_to_dict(db.get().execute("SELECT * FROM papers").fetchone())
    out = qa.ask(uid, paper, "What is it about?")          # no backend: stored, unanswered
    assert out["answer"] is None and not out["connected"]
    os.environ["SR_QA_BACKEND"] = "qa_stub:answer"
    assert qa.answer_pending() == 1
    out = qa.ask(uid, paper, "And the reel?", reel=dict(db.get().execute("SELECT * FROM reels").fetchone()))
    assert out["answer"] == "stub: And the reel? | Flow maps | Hello flow maps" and out["meta"]["sources"] == ["abstract"]
    out = qa.ask(uid, paper, "What happens here?", reel=dict(db.get().execute("SELECT * FROM reels").fetchone()), t=1.0)
    assert out["answer"].endswith("@0:01 Hello flow maps") and out["t_sec"] == 1.0
    assert [m["answer"] is not None for m in qa.history(uid, paper["id"])] == [True, True, True]
    print("OK")
''')

STUB = textwrap.dedent('''
    def answer(question, context, history):
        reel = (context.get("reel") or {}).get("transcript") or ""
        m = (context.get("reel") or {}).get("moment")
        tail = f" @{m['label']} {m['narration']}" if m else ""
        return {"answer": f"stub: {question} | {context['title']}" + (f" | {reel}" if reel else "") + tail, "sources": ["abstract"]}
''')


def test_reel_and_qa_contract(tmp_path):
    (tmp_path / "qa_stub.py").write_text(STUB)
    env = {**os.environ, "SR_DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": f"{REC}{os.pathsep}{tmp_path}"}
    env.pop("SR_QA_BACKEND", None)
    (tmp_path / "data").mkdir()
    res = subprocess.run([sys.executable, "-c", SCRIPT], cwd=REC, env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr[-2000:]
    assert res.stdout.strip().endswith("OK")
