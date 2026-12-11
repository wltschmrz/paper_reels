"""Shareable data snapshot (release/): papers, labels, map, embeddings — no accounts, ratings or secrets.

export_snapshot(out)  writes  scholar_rec.sqlite3.xz  (papers, authors, citations, labels, map coordinates,
                              OpenAlex author counts; user tables emptied, search index dropped, kv secrets removed)
                              embeddings_256.f16.xz  (PCA-256 embeddings, row = papers.emb_idx, float16)
                              pca_256.npz, tsne.pkl.xz (PCA + openTSNE models for new papers), MANIFEST.json
Files above PART_BYTES are split into name.000, name.001, … so each stays under GitHub's 100 MB limit.
restore_snapshot(src) rebuilds data/ from it: DB (+ full-text index), float32 embeddings, models, map payload.
The 1024-d GTE embeddings are not shipped; a zero placeholder keeps row numbers aligned, so refitting the
PCA (`fit-pca`) requires re-embedding first. Everything else (scoring, survey, digests, map placement) works.
"""
from __future__ import annotations

import hashlib
import json
import logging
import lzma
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import config

log = logging.getLogger(__name__)
USER_TABLES = ("users", "sessions", "tracked_authors", "ratings", "bookmarks", "reads", "user_models",
               "digest_items", "emails", "qa_messages", "reel_requests", "reels", "digest_runs")
KEEP_KV = ("grow_cursor",)
PART_BYTES = 90 * 1024 * 1024
SNAPSHOT_FILES = ("scholar_rec.sqlite3.xz", "embeddings_256.f16.xz", "pca_256.npz", "tsne.pkl.xz", "MANIFEST.json")


def _xz(src: Path, dst: Path) -> None:
    with open(src, "rb") as f, lzma.open(dst, "wb", preset=9) as g:
        shutil.copyfileobj(f, g, 1 << 22)


def _unxz(src: Path, dst: Path) -> None:
    with lzma.open(src, "rb") as f, open(dst, "wb") as g:
        shutil.copyfileobj(f, g, 1 << 22)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def _split(p: Path) -> list[str]:
    """Split p into PART_BYTES pieces (p.name.000, …) when it is larger; return the published names."""
    if p.stat().st_size <= PART_BYTES:
        return [p.name]
    names = []
    with open(p, "rb") as f:
        for i, chunk in enumerate(iter(lambda: f.read(PART_BYTES), b"")):
            q = p.with_name(f"{p.name}.{i:03d}")
            q.write_bytes(chunk)
            names.append(q.name)
    p.unlink()
    return names


def _joined(src: Path, name: str, man: dict, tmp_dir: Path) -> Path:
    """Path of the whole file `name`, joining its parts into tmp_dir when it was split."""
    parts = man.get("parts", {}).get(name)
    if not parts:
        return src / name
    out = tmp_dir / f"_{name}"
    with open(out, "wb") as g:
        for part in parts:
            with open(src / part, "rb") as f:
                shutil.copyfileobj(f, g, 1 << 22)
    return out


def export_snapshot(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    for old in out.iterdir():  # previous snapshot, including parts of a different count
        if old.is_file() and old.name.startswith(SNAPSHOT_FILES):
            old.unlink()
    tmp = out / "_scholar_rec.sqlite3"
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(config.DB_PATH, timeout=120)
    dst = sqlite3.connect(tmp)
    src.backup(dst)  # consistent copy while the server / grow job keep writing
    src.close()
    for t in USER_TABLES:
        dst.execute(f"DELETE FROM {t}")
    dst.execute(f"DELETE FROM kv WHERE k NOT IN ({','.join('?' * len(KEEP_KV))})", KEEP_KV)
    dst.execute("DELETE FROM sqlite_sequence")
    dst.execute("DROP TABLE IF EXISTS papers_fts")  # rebuilt on restore
    dst.commit()
    n_papers = dst.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    n_rows = (dst.execute("SELECT MAX(emb_idx) FROM papers").fetchone()[0] or -1) + 1
    days = dst.execute("SELECT MIN(digest_date), MAX(digest_date) FROM papers WHERE digest_date IS NOT NULL").fetchone()
    dst.execute("VACUUM")
    dst.close()
    _xz(tmp, out / "scholar_rec.sqlite3.xz")
    tmp.unlink()
    X = np.fromfile(config.EMB_PATH, dtype=np.float32, count=n_rows * config.EMBED_DIM).reshape(n_rows, config.EMBED_DIM)
    tmp = out / "_emb.f16"
    X.astype(np.float16).tofile(tmp)
    _xz(tmp, out / "embeddings_256.f16.xz")
    tmp.unlink()
    shutil.copyfile(config.PCA_PATH, out / "pca_256.npz")
    _xz(config.TSNE_PATH, out / "tsne.pkl.xz")
    names = list(SNAPSHOT_FILES[:-1])
    parts = {n: _split(out / n) for n in names}
    files = [f for n in names for f in parts[n]]
    man = {"created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "papers": n_papers,
           "embedding_rows": n_rows, "digest_days": list(days), "embed_model": config.EMBED_MODEL,
           "llm_labels": config.LLM_MODEL, "files": {f: {"bytes": (out / f).stat().st_size, "sha256": _sha(out / f)} for f in files},
           "parts": {n: ps for n, ps in parts.items() if ps != [n]}}
    (out / "MANIFEST.json").write_text(json.dumps(man, indent=2))
    log.info("snapshot: %s", man)
    return man


def restore_snapshot(src: Path, force: bool = False) -> dict:
    man = json.loads((src / "MANIFEST.json").read_text())
    for f, meta in man["files"].items():
        if _sha(src / f) != meta["sha256"]:
            raise RuntimeError(f"checksum mismatch: {f}")
    from . import db

    if config.DB_PATH.exists() and not force:
        try:
            has = db.get().execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        except sqlite3.Error:
            has = 0
        if has:
            raise RuntimeError(f"{config.DB_PATH} already holds {has} papers; use --force to overwrite")
    conn = getattr(db._local, "conn", None)  # the CLI opened (and created) the DB: close before replacing it
    if conn is not None:
        conn.close()
        db._local.conn = None
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    for p in (config.DB_PATH, Path(str(config.DB_PATH) + "-wal"), Path(str(config.DB_PATH) + "-shm"),
              config.DATA_DIR / "map.json"):
        p.unlink(missing_ok=True)
    def unpack(name: str, dst: Path) -> None:
        whole = _joined(src, name, man, config.DATA_DIR)
        _unxz(whole, dst)
        if whole.parent != src:
            whole.unlink()

    unpack("scholar_rec.sqlite3.xz", config.DB_PATH)
    tmp = config.DATA_DIR / "_emb.f16"
    unpack("embeddings_256.f16.xz", tmp)
    np.fromfile(tmp, dtype=np.float16).astype(np.float32).tofile(config.EMB_PATH)
    tmp.unlink()
    from . import embed  # raw 1024-d file: zero placeholder of the same row count (sparse), keeps emb_idx aligned
    with open(embed.RAW_PATH, "wb") as f:
        f.truncate(man["embedding_rows"] * embed.RAW_DIM * 2)
    pca = _joined(src, "pca_256.npz", man, config.DATA_DIR)
    shutil.copyfile(pca, config.PCA_PATH)
    if pca.parent != src:
        pca.unlink()
    unpack("tsne.pkl.xz", config.TSNE_PATH)
    from . import maps

    db.init()  # recreates the (empty) full-text table and any missing columns
    conn = db.get()
    authors: dict[str, list[str]] = {}
    for pid, a in conn.execute("SELECT paper_id, author FROM paper_authors ORDER BY paper_id, pos"):
        authors.setdefault(pid, []).append(a)
    rows = conn.execute("SELECT id, title, abstract, keywords FROM papers").fetchall()
    with db.tx() as c:
        c.execute("DELETE FROM papers_fts")
        c.executemany("INSERT INTO papers_fts (id, title, abstract, authors, keywords) VALUES (?,?,?,?,?)",
                      [(r["id"], r["title"], r["abstract"], " ".join(authors.get(r["id"], [])),
                        " ".join(json.loads(r["keywords"] or "[]"))) for r in rows])
    maps.invalidate()
    maps.payload()
    log.info("restored %d papers into %s", man["papers"], config.DATA_DIR)
    return man
