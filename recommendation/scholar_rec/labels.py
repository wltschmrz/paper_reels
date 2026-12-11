"""Runs the LLM labelling worker for unlabelled papers and stores normalised labels."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

from . import config, db

log = logging.getLogger(__name__)
WORKER = config.PKG_DIR / "label_worker.py"


def _python() -> str:
    if config.VLLM_PYTHON:
        return config.VLLM_PYTHON
    guess = config.REC_DIR.parent.parent / ".venv_vllm" / "bin" / "python"
    return str(guess) if guess.exists() else sys.executable


def _clean(s: str | None) -> str | None:
    if not s:
        return None
    s = re.sub(r"\s+", " ", s).strip().strip(".;\"'")
    if not s or s.lower() == "none":
        return None
    # Title-case short labels but keep acronyms (e.g. "LLM", "3D")
    return " ".join(w if (w.isupper() or any(c.isdigit() for c in w)) else (w[:1].upper() + w[1:]) for w in s.split())


def _field(s: str | None) -> str:
    if not s:
        return "Other"
    low = s.lower().strip()
    for f in config.FIELDS:
        if f.lower() == low:
            return f
    for f in config.FIELDS:
        if f.lower() in low or low in f.lower():
            return f
    return "Other"


def label_missing(limit: int | None = None, chunk: int = 40000, relabel_all: bool = False,
                  ids: list[str] | None = None) -> int:
    """Label papers without labels (optionally only `ids`; every paper with relabel_all, old labels stay
    until replaced)."""
    conn = db.get()
    if ids is not None:
        if not ids:
            return 0
        rows = [r for i in range(0, len(ids), 900) for r in conn.execute(
            f"SELECT id, title, abstract FROM papers WHERE field IS NULL AND id IN ({','.join('?' * len(ids[i:i + 900]))})",
            ids[i:i + 900])]
    else:
        where = "" if relabel_all else "WHERE field IS NULL"
        rows = conn.execute(f"SELECT id, title, abstract FROM papers {where} ORDER BY in_archive DESC, rowid"
                            + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    if not rows:
        return 0
    total = 0
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        with tempfile.TemporaryDirectory(dir=config.DATA_DIR) as td:
            inp, out = os.path.join(td, "in.jsonl"), os.path.join(td, "out.jsonl")
            with open(inp, "w") as f:
                for r in part:
                    f.write(json.dumps({"id": r["id"], "title": r["title"], "abstract": r["abstract"]}) + "\n")
            env = dict(os.environ)
            env["HF_HOME"] = os.path.abspath(env.get("HF_HOME") or str(config.REC_DIR.parent.parent / ".hf_cache"))
            snap = os.path.join(env["HF_HOME"], "hub", "models--" + config.LLM_MODEL.replace("/", "--"), "snapshots")
            if os.path.isdir(snap) and os.listdir(snap):
                env.setdefault("HF_HUB_OFFLINE", "1")  # model already downloaded: skip rate-limited Hub checks
            cmd = [_python(), str(WORKER), inp, out, "--model", config.LLM_MODEL, "--fields", ",".join(config.FIELDS)]
            log.info("labelling %d papers with %s", len(part), config.LLM_MODEL)
            subprocess.run(cmd, check=True, env=env, cwd=td)
            results = [json.loads(l) for l in open(out)]
        total += store_labels(results, {r["id"]: r["abstract"] for r in part})
    return total


def store_labels(results: list[dict], abstracts: dict[str, str]) -> int:
    # papers_fts.id is UNINDEXED: look rowids up once (one scan) instead of one full scan per UPDATE,
    # which kept the write lock for minutes and blocked the web server.
    want = {d["id"] for d in results}
    fts_rowid = {r[1]: r[0] for r in db.get().execute("SELECT rowid, id FROM papers_fts") if r[1] in want}
    with db.tx() as conn:
        for d in results:
            ks = d.get("key_sentence")
            ab = abstracts.get(d["id"], "")
            if ks and ks.strip().rstrip(".") not in ab:
                ks = None  # must be verbatim; otherwise no highlight
            kws = [k for k in (_clean(k) for k in d.get("keywords") or []) if k]
            conn.execute(
                "UPDATE papers SET field=?, subfield=?, sub_subfield=?, keywords=?, method=?, key_sentence=? WHERE id=?",
                (_field(d.get("field")), _clean(d.get("subfield")), _clean(d.get("sub_subfield")),
                 json.dumps(kws, ensure_ascii=False), _clean(d.get("method")), ks, d["id"]))
            if d["id"] in fts_rowid:
                conn.execute("UPDATE papers_fts SET keywords=? WHERE rowid=?", (" ".join(kws), fts_rowid[d["id"]]))
    canonicalize()
    return len(results)


def canonicalize() -> None:
    """Merge surface variants of subfield / sub_subfield labels (case, plural, '&' vs 'and')."""
    conn = db.get()
    for col in ("subfield", "sub_subfield"):
        rows = conn.execute(f"SELECT {col} AS v, COUNT(*) AS n FROM papers WHERE {col} IS NOT NULL GROUP BY {col}").fetchall()
        groups: dict[str, Counter] = {}
        for r in rows:
            k = re.sub(r"[^a-z0-9]+", " ", r["v"].lower().replace("&", " and ")).strip()
            k = re.sub(r"s\b", "", k)  # crude singularisation
            groups.setdefault(k, Counter())[r["v"]] += r["n"]
        with db.tx() as c:
            for variants in groups.values():
                if len(variants) > 1:
                    best = variants.most_common(1)[0][0]
                    for v in variants:
                        if v != best:
                            c.execute(f"UPDATE papers SET {col}=? WHERE {col}=?", (best, v))
