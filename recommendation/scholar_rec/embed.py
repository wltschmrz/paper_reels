"""Paper embeddings: GTE-Large on "title [SEP] abstract", PCA to 256-d (Scholar Inbox Sec. 3.3/4.1).

Storage (append-only, row = papers.emb_idx):
  raw_1024.f16      float16 [n, 1024]  L2-normalised GTE output
  embeddings_256.f32 float32 [n, 256]  PCA projection used by the recommender, maps and similarity
"""
from __future__ import annotations

import contextlib
import logging
import os
import threading

import numpy as np

from . import config, db

log = logging.getLogger(__name__)
RAW_PATH = config.DATA_DIR / "raw_1024.f16"
RAW_DIM = 1024
_model = None
_model_lock = threading.Lock()
_cache = {"n": -1, "X": None}


def get_model():
    global _model
    with _model_lock:
        if _model is None:
            import torch
            from sentence_transformers import SentenceTransformer

            dev = os.environ.get("SR_EMBED_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")
            try:  # cached copy first: the Hub's HEAD checks get rate-limited (HTTP 429) and stall startup
                _model = SentenceTransformer(config.EMBED_MODEL, device=dev, local_files_only=True)
            except Exception:
                _model = SentenceTransformer(config.EMBED_MODEL, device=dev)
            _model.max_seq_length = config.EMBED_MAX_TOKENS
            if dev.startswith("cuda"):
                _model.half()
        return _model


def paper_text(title: str, abstract: str) -> str:
    return f"{title} [SEP] {abstract}"


def encode(texts: list[str], batch_size: int = 64) -> np.ndarray:
    m = get_model()
    with _model_lock:
        X = m.encode(texts, batch_size=batch_size, normalize_embeddings=True, convert_to_numpy=True,
                     show_progress_bar=len(texts) > 2000)
    return X.astype(np.float32)


def _n_rows(path, dim, itemsize) -> int:
    return os.path.getsize(path) // (dim * itemsize) if path.exists() else 0


def load_raw() -> np.ndarray:
    n = _n_rows(RAW_PATH, RAW_DIM, 2)
    return np.fromfile(RAW_PATH, dtype=np.float16, count=n * RAW_DIM).reshape(n, RAW_DIM) if n else np.zeros((0, RAW_DIM), np.float16)


def load_matrix() -> np.ndarray:
    """256-d matrix (cached, reloaded when the file grows)."""
    n = _n_rows(config.EMB_PATH, config.EMBED_DIM, 4)
    if _cache["n"] != n:
        _cache["X"] = (np.fromfile(config.EMB_PATH, dtype=np.float32, count=n * config.EMBED_DIM)
                       .reshape(n, config.EMBED_DIM) if n else np.zeros((0, config.EMBED_DIM), np.float32))
        _cache["n"] = n
    return _cache["X"]


def pca_ready() -> bool:
    return config.PCA_PATH.exists()


def project(raw: np.ndarray) -> np.ndarray:
    p = np.load(config.PCA_PATH)
    return ((raw.astype(np.float32) - p["mean"]) @ p["components"].T).astype(np.float32)


def fit_pca() -> None:
    """Fit PCA-256 on the archive and (re)write the 256-d matrix for every embedded paper."""
    from sklearn.decomposition import PCA

    raw = load_raw().astype(np.float32)
    rows = [r["emb_idx"] for r in db.get().execute(
        "SELECT emb_idx FROM papers WHERE in_archive=1 AND emb_idx IS NOT NULL")]
    pca = PCA(n_components=config.EMBED_DIM, random_state=0).fit(raw[rows])
    np.savez(config.PCA_PATH, mean=pca.mean_.astype(np.float32), components=pca.components_.astype(np.float32),
             explained=pca.explained_variance_ratio_.astype(np.float32))
    project(raw).tofile(config.EMB_PATH)
    _cache["n"] = -1
    log.info("PCA fitted on %d archive papers; explained variance %.3f", len(rows), pca.explained_variance_ratio_.sum())


@contextlib.contextmanager
def _file_lock():
    import fcntl

    config.ensure_dirs()
    with open(config.DATA_DIR / ".embed.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def embed_missing(limit: int | None = None, batch: int = 4096, ids: list[str] | None = None) -> int:
    """Embed papers without emb_idx (optionally only `ids`); append raw (+256-d if PCA exists)."""
    conn = db.get()
    if ids is not None:
        if not ids:
            return 0
        rows = conn.execute(f"SELECT id, title, abstract FROM papers WHERE emb_idx IS NULL AND id IN ({','.join('?' * len(ids))})",
                            ids).fetchall()
    else:
        q = "SELECT id, title, abstract FROM papers WHERE emb_idx IS NULL ORDER BY in_archive DESC, rowid"
        rows = conn.execute(q + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        X = encode([paper_text(r["title"], r["abstract"]) for r in chunk])
        with _file_lock():
            ids = [r["id"] for r in chunk]
            still = {r["id"] for r in conn.execute(
                f"SELECT id FROM papers WHERE emb_idx IS NULL AND id IN ({','.join('?' * len(ids))})", ids)}
            keep = [j for j, r in enumerate(chunk) if r["id"] in still]
            if not keep:
                continue
            X = X[keep]
            chunk = [chunk[j] for j in keep]
            start = _n_rows(RAW_PATH, RAW_DIM, 2)
            if pca_ready() and _n_rows(config.EMB_PATH, config.EMBED_DIM, 4) != start:
                raise RuntimeError("embedding files out of sync; run `python -m scholar_rec fit-pca`")
            with open(RAW_PATH, "ab") as f:
                X.astype(np.float16).tofile(f)
            if pca_ready():
                with open(config.EMB_PATH, "ab") as f:
                    project(X).tofile(f)
            with db.tx() as c:
                c.executemany("UPDATE papers SET emb_idx=? WHERE id=?",
                              [(start + j, r["id"]) for j, r in enumerate(chunk)])
        done += len(chunk)
        log.info("embedded %d/%d", done, len(rows))
    _cache["n"] = -1
    return done


def embed_ids(ids: list[str]) -> None:
    """Embed specific (e.g. user-added seed) papers immediately."""
    for i in range(0, len(ids), 500):
        embed_missing(ids=ids[i:i + 500])
