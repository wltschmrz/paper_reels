"""SQLite storage: paper archive, users, ratings, digests, outbox."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,              -- 'arxiv:2612.01234' / 'openreview:<forum>'
    source TEXT NOT NULL,             -- arxiv | openreview
    source_id TEXT NOT NULL,
    version TEXT,
    title TEXT NOT NULL,
    abstract TEXT NOT NULL,
    authors TEXT NOT NULL,            -- JSON list
    published TEXT,                   -- ISO datetime of v1 / public date
    updated TEXT,
    primary_category TEXT,
    categories TEXT,                  -- JSON list
    comment TEXT,
    journal_ref TEXT,
    venue TEXT,
    url TEXT,
    pdf_url TEXT,
    digest_date TEXT,                 -- YYYY-MM-DD the paper appears in a daily digest (NULL = archive only)
    in_archive INTEGER DEFAULT 0,     -- part of the Scholar-Map/training archive
    field TEXT, subfield TEXT, sub_subfield TEXT,
    keywords TEXT,                    -- JSON list
    method TEXT,
    key_sentence TEXT,
    emb_idx INTEGER UNIQUE,           -- row in embeddings_256.f32
    map_x REAL, map_y REAL,
    added_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_papers_digest ON papers(digest_date);
CREATE INDEX IF NOT EXISTS idx_papers_emb ON papers(emb_idx);
CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id TEXT NOT NULL, author TEXT NOT NULL, author_norm TEXT NOT NULL, pos INTEGER,
    PRIMARY KEY (paper_id, pos)
);
CREATE INDEX IF NOT EXISTS idx_pa_norm ON paper_authors(author_norm);
CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(id UNINDEXED, title, abstract, authors, keywords);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    onboarding_step TEXT DEFAULT 'seeds',      -- seeds | rating | done
    email_days TEXT DEFAULT '[0,1,2,3,4]',     -- weekdays (Mon=0) on which the digest e-mail is sent
    email_enabled INTEGER DEFAULT 1,
    min_score INTEGER DEFAULT 50,              -- digest shows papers with relevance >= min_score
    max_papers INTEGER DEFAULT 100,
    is_synthetic INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS tracked_authors (
    user_id INTEGER NOT NULL, author TEXT NOT NULL, author_norm TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, author_norm)
);
CREATE TABLE IF NOT EXISTS ratings (
    user_id INTEGER NOT NULL, paper_id TEXT NOT NULL,
    rating INTEGER NOT NULL,                   -- +1 like / -1 dislike
    origin TEXT,                               -- seed | onboarding | digest | search | map | similar
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, paper_id)
);
CREATE TABLE IF NOT EXISTS bookmarks (
    user_id INTEGER NOT NULL, paper_id TEXT NOT NULL, created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, paper_id)
);
CREATE TABLE IF NOT EXISTS reads (
    user_id INTEGER NOT NULL, paper_id TEXT NOT NULL, created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_reads_paper ON reads(paper_id, created_at);
CREATE TABLE IF NOT EXISTS user_models (
    user_id INTEGER PRIMARY KEY, coef BLOB NOT NULL, intercept REAL NOT NULL, scale REAL NOT NULL, scale_neg REAL,
    n_pos INTEGER, n_neg INTEGER, n_random INTEGER, trained_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS digest_items (
    user_id INTEGER NOT NULL, digest_date TEXT NOT NULL, paper_id TEXT NOT NULL,
    score INTEGER NOT NULL, rank INTEGER NOT NULL,
    PRIMARY KEY (user_id, digest_date, paper_id)
);
CREATE TABLE IF NOT EXISTS digest_runs (
    digest_date TEXT PRIMARY KEY, n_papers INTEGER, sources TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, to_addr TEXT, subject TEXT,
    html TEXT, text TEXT, digest_date TEXT, status TEXT, error TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);

-- Reels: short-form videos about a paper (produced by the reel-generation pipeline, see reels.py)
CREATE TABLE IF NOT EXISTS reels (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(id),
    title TEXT, video_url TEXT NOT NULL, thumbnail_url TEXT, duration REAL,
    style TEXT, lang TEXT, creator TEXT, transcript TEXT, meta TEXT,
    source TEXT, created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_reels_paper ON reels(paper_id);
CREATE TABLE IF NOT EXISTS reel_requests (
    paper_id TEXT PRIMARY KEY, user_id INTEGER, n_requests INTEGER DEFAULT 1,
    status TEXT DEFAULT 'queued', error TEXT,
    created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
);
-- Paper / reel question answering (answered by the QA model, see qa.py)
CREATE TABLE IF NOT EXISTS qa_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, paper_id TEXT NOT NULL, reel_id TEXT,
    question TEXT NOT NULL, answer TEXT, backend TEXT, meta TEXT, created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_qa_user_paper ON qa_messages(user_id, paper_id);
CREATE TABLE IF NOT EXISTS oa_authors (id TEXT PRIMARY KEY, name TEXT, cited_by_count INTEGER, updated_at TEXT);
"""

_local = threading.local()


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def get() -> sqlite3.Connection:
    """Per-thread connection."""
    c = getattr(_local, "conn", None)
    if c is None:
        c = connect()
        _local.conn = c
    return c


def init() -> None:
    conn = get()
    conn.executescript(SCHEMA)
    tcols = {r[1] for r in conn.execute("PRAGMA table_info(tracked_authors)")}
    for col in ("author_key", "institution"):
        if col not in tcols:
            conn.execute(f"ALTER TABLE tracked_authors ADD COLUMN {col} TEXT")
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(papers)")}
    if "citations" not in pcols:  # OpenAlex cited_by_count (sources/citations.py)
        conn.execute("ALTER TABLE papers ADD COLUMN citations INTEGER")
    if "notable_authors" not in pcols:  # {author name: total citations} for authors >= SR_NOTABLE_MIN_CITATIONS
        conn.execute("ALTER TABLE papers ADD COLUMN notable_authors TEXT")
    if "oa_authors_checked" not in pcols:  # date of the OpenAlex authorship lookup ('missing:<date>' if not indexed)
        conn.execute("ALTER TABLE papers ADD COLUMN oa_authors_checked TEXT")
    if "in_survey" not in pcols:  # well-cited papers offered in the onboarding survey
        conn.execute("ALTER TABLE papers ADD COLUMN in_survey INTEGER DEFAULT 0")
    ucols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "weekly_email" not in ucols:  # Monday weekly-digest e-mail
        conn.execute("ALTER TABLE users ADD COLUMN weekly_email INTEGER DEFAULT 1")
    qcols = {r[1] for r in conn.execute("PRAGMA table_info(qa_messages)")}
    if "t_sec" not in qcols:  # moment of the reel the question refers to (seconds)
        conn.execute("ALTER TABLE qa_messages ADD COLUMN t_sec REAL")
    if "is_admin" not in ucols:  # may start paid reel generation (also SR_ADMIN_EMAILS)
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
    rcols = {r[1] for r in conn.execute("PRAGMA table_info(reel_requests)")}
    for col, typ in (("job_id", "TEXT"), ("stage", "TEXT"), ("progress", "REAL"), ("requested_by", "INTEGER"),
                     ("backend_paper_id", "TEXT"), ("preset_id", "TEXT")):  # video pipeline job (reel_generator.py)
        if col not in rcols:
            conn.execute(f"ALTER TABLE reel_requests ADD COLUMN {col} {typ}")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(user_models)")}
    if "scale_neg" not in cols:
        conn.execute("ALTER TABLE user_models ADD COLUMN scale_neg REAL")
    conn.commit()


@contextmanager
def tx():
    conn = get()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def norm_author(name: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = "".join(ch if ch.isalnum() or ch == " " else " " for ch in s)
    return " ".join(s.split())


PAPER_COLS = [
    "id", "source", "source_id", "version", "title", "abstract", "authors", "published", "updated",
    "primary_category", "categories", "comment", "journal_ref", "venue", "url", "pdf_url",
    "digest_date", "in_archive",
]


def upsert_papers(papers: Iterable[dict[str, Any]]) -> int:
    """Insert new papers (metadata only). Existing rows keep labels/embeddings; flags are OR-ed."""
    n = 0
    with tx() as conn:
        for p in papers:
            row = {k: p.get(k) for k in PAPER_COLS}
            row["authors"] = json.dumps(p.get("authors") or [], ensure_ascii=False)
            row["categories"] = json.dumps(p.get("categories") or [])
            row["in_archive"] = int(bool(p.get("in_archive")))
            cur = conn.execute("SELECT digest_date, in_archive FROM papers WHERE id=?", (row["id"],)).fetchone()
            if cur:
                conn.execute(
                    "UPDATE papers SET in_archive=MAX(in_archive, ?), digest_date=COALESCE(digest_date, ?) WHERE id=?",
                    (row["in_archive"], row["digest_date"], row["id"]),
                )
                continue
            conn.execute(
                f"INSERT INTO papers ({','.join(PAPER_COLS)}) VALUES ({','.join('?' * len(PAPER_COLS))})",
                [row[k] for k in PAPER_COLS],
            )
            for i, a in enumerate(p.get("authors") or []):
                conn.execute(
                    "INSERT OR IGNORE INTO paper_authors VALUES (?,?,?,?)", (row["id"], a, norm_author(a), i)
                )
            conn.execute(
                "INSERT INTO papers_fts (id, title, abstract, authors, keywords) VALUES (?,?,?,?,?)",
                (row["id"], row["title"], row["abstract"], " ".join(p.get("authors") or []), ""),
            )
            n += 1
    return n


def paper_row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in ("authors", "categories", "keywords"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except Exception:
                d[k] = []
        else:
            d[k] = []
    return d


def kv_get(k: str, default: str | None = None) -> str | None:
    r = get().execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(k: str, v: str) -> None:
    with tx() as conn:
        conn.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
