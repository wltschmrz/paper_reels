"""Runtime configuration (environment variables with safe defaults).

Values follow Scholar Inbox (Flicke et al., arXiv:2504.08385) where the paper
states them; the remaining choices are marked as inferred in
README_recommendation.md.
"""
from __future__ import annotations

import os
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
REC_DIR = PKG_DIR.parent
DATA_DIR = Path(os.environ.get("SR_DATA_DIR", REC_DIR / "data")).resolve()
WEB_DIR = REC_DIR / "web"
REELS_DIR = DATA_DIR / "reels"  # video/thumbnail files served at /media/reels/

DB_PATH = DATA_DIR / "scholar_rec.sqlite3"
EMB_PATH = DATA_DIR / "embeddings_256.f32"  # row-major float32 [n, 256]
RAW_EMB_DIR = DATA_DIR / "raw_emb"  # 1024-d GTE outputs (before PCA), per batch
PCA_PATH = DATA_DIR / "pca_256.npz"
TSNE_PATH = DATA_DIR / "tsne.pkl"
OUTBOX_DIR = DATA_DIR / "outbox"

# --- paper representation (Sec. 3.3 / 4.1) ---
EMBED_MODEL = os.environ.get("SR_EMBED_MODEL", "thenlper/gte-large")  # GTE-Large, 1024-d
EMBED_DIM = 256  # PCA target dimension used in production
EMBED_MAX_TOKENS = 512

# --- LLM labelling (App. 6.1, Listing 1; the paper uses Qwen2.5 — we use the newer Qwen3.5-9B, non-thinking) ---
LLM_MODEL = os.environ.get("SR_LLM_MODEL", "Qwen/Qwen3.5-9B")
VLLM_PYTHON = os.path.abspath(os.environ["SR_VLLM_PYTHON"]) if os.environ.get("SR_VLLM_PYTHON") else ""  # interpreter with vllm

# --- per-user logistic regression (Sec. 3.1.1, 6.3) ---
LR_C = float(os.environ.get("SR_LR_C", 0.1))
LR_V = float(os.environ.get("SR_LR_V", 0.8))
LR_S = float(os.environ.get("SR_LR_S", 5.0))
# Relevance scale. Empty (default): logit 0 -> 0 and the archive's 99.9th percentile -> 100. "a,b,c" calibrates
# it per user by rate instead: about a of one day's new papers score >= 0, b score >= 50 and c score 100.
REL_PER_DAY = tuple(float(x) for x in os.environ.get("SR_REL_PER_DAY", "").split(",") if x.strip())
if len(REL_PER_DAY) != 3:
    REL_PER_DAY = ()
# Digest threshold of new accounts ("Show papers with relevance >= ..." in Settings).
DEFAULT_MIN_SCORE = int(os.environ.get("SR_DEFAULT_MIN_SCORE", 50))
N_RANDOM_NEG = int(os.environ.get("SR_N_RANDOM_NEG", 5000))

# --- onboarding ---
ONBOARD_MIN_SEEDS = 10  # liked papers required before the rating survey
ONBOARD_MIN_RATINGS = 20
ONBOARD_TARGET_RATINGS = 25

# --- digest / mail ---
BASE_URL = os.environ.get("SR_BASE_URL", "http://localhost:8618")
# Optional file holding the public base URL (e.g. a Cloudflare quick tunnel whose URL changes on restart);
# read on every use so a restarted tunnel does not require restarting the server.
BASE_URL_FILE = os.environ.get("SR_BASE_URL_FILE", "")


def base_url() -> str:
    if BASE_URL_FILE:
        try:
            u = Path(BASE_URL_FILE).read_text().strip()
            if u:
                return u.rstrip("/")
        except OSError:
            pass
    return BASE_URL.rstrip("/")
SMTP_HOST = os.environ.get("SR_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SR_SMTP_PORT", 587))
SMTP_USER = os.environ.get("SR_SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SR_SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SR_SMTP_FROM", SMTP_USER or "inbox@localhost")
SMTP_STARTTLS = os.environ.get("SR_SMTP_STARTTLS", "1") == "1"
DAILY_RUN_HOUR_KST = int(os.environ.get("SR_DAILY_HOUR", 10))  # collection, after arXiv announcement (≈09:00 KST)
DAILY_MAIL_HOUR_KST = int(os.environ.get("SR_DAILY_MAIL_HOUR", 12))   # daily digest e-mail at noon KST
WEEKLY_MAIL_HOUR_KST = int(os.environ.get("SR_WEEKLY_MAIL_HOUR", 10))  # weekly digest e-mail, Mondays
WEEKLY_MAX_PAPERS = int(os.environ.get("SR_WEEKLY_MAX_PAPERS", 100))
ENABLE_SCHEDULER = os.environ.get("SR_SCHEDULER", "0") == "1"

# --- sources ---
ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_DELAY_S = 3.1  # arXiv API terms: one request every 3 s
HTTP_UA = "paper-reels-recommendation/0.1 (research prototype)"
OPENREVIEW_API = "https://api2.openreview.net"
OPENREVIEW_USER = os.environ.get("SR_OPENREVIEW_USER", "")
OPENREVIEW_PASSWORD = os.environ.get("SR_OPENREVIEW_PASSWORD", "")
OPENREVIEW_VENUES = [v for v in os.environ.get("SR_OPENREVIEW_VENUES", "ICLR.cc/2027/Conference").split(",") if v]

# Field list shown to the labelling LLM (the paper uses a handcrafted discipline list).
FIELDS = [
    "Astronomy", "Biology", "Chemistry", "Computer Science", "Earth Science", "Economics",
    "Electrical Engineering", "Engineering", "Finance", "Linguistics", "Materials Science",
    "Mathematics", "Medicine", "Neuroscience", "Philosophy", "Physics", "Psychology",
    "Sociology", "Statistics",
]


# --- integration with the QA model service and the video pipeline (README "Reels and QA integration") ---
# QA model service (backend/qa/server.py on the GPU machine); used by scholar_rec.qa_client (SR_QA_BACKEND).
QA_URL = os.environ.get("SR_QA_URL", "").rstrip("/")
QA_TOKEN = os.environ.get("SR_QA_TOKEN", "")              # sent as X-QA-Token if the QA service sets SS_QA_TOKEN
QA_TIMEOUT_S = float(os.environ.get("SR_QA_TIMEOUT_SEC", 240))  # first question on a paper includes PDF prefill
# Video pipeline owner API (backend/app/api.py) + its worker; used by scholar_rec.reel_generator (SR_REEL_GENERATOR).
SS_URL = os.environ.get("SR_SS_URL", "").rstrip("/")
SS_TOKEN = os.environ.get("SR_SS_TOKEN", "")              # = SS_API_TOKEN of the owner API; server-side only
REEL_PRESET = os.environ.get("SR_REEL_PRESET", "reference_quality_ko")
REEL_PROVIDERS = tuple(x.strip() for x in os.environ.get("SR_REEL_PROVIDERS", "anthropic").split(",") if x.strip())
REEL_AUTO_PUBLISH = os.environ.get("SR_REEL_AUTO_PUBLISH", "0") == "1"  # publish jobs whose validation passed
REEL_SYNC_S = int(os.environ.get("SR_REEL_SYNC_SEC", 60))
REEL_BATCH_MAX = int(os.environ.get("SR_REEL_BATCH_MAX", 30))
# Only these accounts (plus users.is_admin = 1) may start paid reel generation.
ADMIN_EMAILS = {e.strip().lower() for e in os.environ.get("SR_ADMIN_EMAILS", "").split(",") if e.strip()}
PDF_HOSTS = {h.strip().lower() for h in os.environ.get("SR_PDF_HOSTS", "arxiv.org,export.arxiv.org,openreview.net").split(",")
             if h.strip()}


def tmp_dir() -> Path:
    """Scratch space for downloads (not served, unlike REELS_DIR)."""
    d = DATA_DIR / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure_dirs() -> None:
    for d in (DATA_DIR, RAW_EMB_DIR, OUTBOX_DIR):
        d.mkdir(parents=True, exist_ok=True)
