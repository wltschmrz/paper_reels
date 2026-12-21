"""Per-user content-based recommender (Scholar Inbox Sec. 3.1.1).

Logistic regression on 256-d GTE-Large/PCA embeddings, trained on explicit ratings
(+1 / -1) plus `N_RANDOM_NEG` randomly sampled un-rated archive papers as weak negatives.

Sample weights (Eq. 1) — total negative weight is S times the total positive weight:
    S*nP*wP = nN*wN + nR*wR
    w~P = 1/nP,  w~N = S*V/(V*nN + (1-V)*nR),  w~R = S*(1-V)/(V*nN + (1-V)*nR)
    wX  = nT * w~X                                  (nT = nP + nN + nR)
Standard configuration C=0.1, V=0.8, S=5.0.

Relevance: the decision function is mapped linearly to [-100, 100] (Fig. 4). The paper does not
give the anchors; we keep logit 0 (the decision boundary) at 0 and scale each side separately:
the 99.9th percentile of the user's logits over the archive maps to +100 and the 1st percentile
to -100 (piecewise linear, clipped).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from datetime import date, timedelta

import numpy as np
from sklearn.linear_model import LogisticRegression

from . import config, db, embed

log = logging.getLogger(__name__)


@dataclass
class UserModel:
    coef: np.ndarray
    intercept: float
    scale: float          # positive side: logit that maps to +100
    scale_neg: float      # negative side: |logit| that maps to -100
    n_pos: int
    n_neg: int
    n_random: int
    version: str
    zero: float = 0.0     # logit that maps to 0 (0 = the decision boundary)
    mid: float | None = None  # logit that maps to 50; None = linear from 0 to scale

    def logits(self, X: np.ndarray) -> np.ndarray:
        return X @ self.coef + self.intercept

    def relevance(self, X: np.ndarray) -> np.ndarray:
        lg = self.logits(X)
        if self.mid is None:
            r = np.where(lg > 0, lg / self.scale, lg / self.scale_neg) * 100.0
        else:  # rate calibration (config.REL_PER_DAY): zero -> 0, mid -> 50, scale -> 100, zero - scale_neg -> -100
            r = np.where(lg >= self.mid, 50.0 + 50.0 * (lg - self.mid) / (self.scale - self.mid),
                         np.where(lg >= self.zero, 50.0 * (lg - self.zero) / (self.mid - self.zero),
                                  100.0 * (lg - self.zero) / self.scale_neg))
        return np.clip(np.rint(r), -100, 100).astype(int)


_models: dict[int, UserModel] = {}
_lock = threading.Lock()
_archive_cache: dict = {"key": None, "idx": None}


def sample_weights(nP: int, nN: int, nR: int, S: float = config.LR_S, V: float = config.LR_V):
    nT = nP + nN + nR
    denom = V * nN + (1 - V) * nR
    wP = 1.0 / nP
    wN = S * V / denom if denom else 0.0
    wR = S * (1 - V) / denom if denom else 0.0
    return nT * wP, nT * wN, nT * wR


def fit_lr(Xp: np.ndarray, Xn: np.ndarray, Xr: np.ndarray, C: float = config.LR_C, S: float = config.LR_S,
           V: float = config.LR_V) -> tuple[np.ndarray, float]:
    wP, wN, wR = sample_weights(len(Xp), len(Xn), len(Xr), S, V)
    X = np.vstack([Xp, Xn, Xr]) if len(Xn) else np.vstack([Xp, Xr])
    y = np.r_[np.ones(len(Xp)), np.zeros(len(Xn) + len(Xr))]
    w = np.r_[np.full(len(Xp), wP), np.full(len(Xn), wN), np.full(len(Xr), wR)]
    clf = LogisticRegression(C=C, max_iter=3000, tol=1e-6)
    clf.fit(X, y, sample_weight=w)
    return clf.coef_[0].astype(np.float32), float(clf.intercept_[0])


def archive_rows() -> np.ndarray:
    """emb_idx of archive papers (pool for random negatives, score calibration and active learning)."""
    n = db.get().execute("SELECT COUNT(*), MAX(emb_idx) FROM papers WHERE in_archive=1 AND emb_idx IS NOT NULL").fetchone()
    key = tuple(n)
    if _archive_cache["key"] != key:
        _archive_cache["idx"] = np.array([r[0] for r in db.get().execute(
            "SELECT emb_idx FROM papers WHERE in_archive=1 AND emb_idx IS NOT NULL ORDER BY emb_idx")], dtype=np.int64)
        _archive_cache["key"] = key
    return _archive_cache["idx"]


def user_ratings(user_id: int) -> list:
    return db.get().execute(
        "SELECT r.paper_id, r.rating, r.origin, p.emb_idx FROM ratings r JOIN papers p ON p.id=r.paper_id "
        "WHERE r.user_id=? AND p.emb_idx IS NOT NULL", (user_id,)).fetchall()


def _version(user_id: int) -> str:
    r = db.get().execute("SELECT COUNT(*), MAX(created_at), SUM(rating) FROM ratings WHERE user_id=?", (user_id,)).fetchone()
    day = db.get().execute("SELECT MAX(digest_date) FROM papers").fetchone()[0] if config.REL_PER_DAY else ""
    return f"{r[0]}|{r[1]}|{r[2]}|{len(embed.load_matrix())}|{day}"


def train(user_id: int, ratings=None, n_random: int = config.N_RANDOM_NEG, seed: int | None = None,
          C: float = config.LR_C, S: float = config.LR_S, V: float = config.LR_V) -> UserModel | None:
    X = embed.load_matrix()
    ratings = ratings if ratings is not None else user_ratings(user_id)
    pos = np.array([r["emb_idx"] for r in ratings if r["rating"] > 0], dtype=np.int64)
    neg = np.array([r["emb_idx"] for r in ratings if r["rating"] < 0], dtype=np.int64)
    if len(pos) == 0:
        return None
    pool = archive_rows()
    rated = set(pos.tolist()) | set(neg.tolist())
    rng = np.random.default_rng(user_id if seed is None else seed)
    cand = pool[~np.isin(pool, list(rated))]
    rnd = rng.choice(cand, size=min(n_random, len(cand)), replace=False)
    coef, b = fit_lr(X[pos], X[neg], X[rnd], C=C, S=S, V=V)
    lg = X[pool] @ coef + b
    scale = float(max(np.quantile(lg, 0.999), 0.25))
    scale_neg = float(max(-np.quantile(lg, 0.01), 0.25))
    m = UserModel(coef, b, scale, scale_neg, len(pos), len(neg), len(rnd), _version(user_id))
    recent, n_days = calibration_rows()
    if config.REL_PER_DAY and n_days and len(recent) >= 2000:
        # Rate calibration: of one day's new papers about REL_PER_DAY[0] score >= 0, [1] score >= 50 and
        # [2] score 100 for this user, measured on the papers of the latest digest days.
        lr = X[recent] @ coef + b
        per_day = len(recent) / n_days
        z0, z50, z100 = (float(np.quantile(lr, min(1.0, max(0.0, 1.0 - k / per_day)))) for k in config.REL_PER_DAY)
        z50 = max(z50, z0 + 1e-3)
        z100 = max(z100, z50 + 1e-3)
        m.zero, m.mid, m.scale = z0, z50, z100
        m.scale_neg = float(max(z0 - np.quantile(lr, 0.01), 0.25))
    return m


_recent_cache: dict = {"key": None, "idx": None, "days": 0}


def calibration_rows(n_days: int = 10) -> tuple[np.ndarray, int]:
    """emb_idx of the papers of the latest digest days (pool for the rate calibration) and the day count."""
    c = db.get()
    days = [r[0] for r in c.execute("SELECT DISTINCT digest_date FROM papers WHERE digest_date IS NOT NULL "
                                    "ORDER BY digest_date DESC LIMIT ?", (n_days,))]
    key = (tuple(days), c.execute("SELECT MAX(emb_idx) FROM papers").fetchone()[0])
    if _recent_cache["key"] != key:
        idx = [r[0] for r in c.execute(f"SELECT emb_idx FROM papers WHERE emb_idx IS NOT NULL AND digest_date IN "
                                       f"({','.join('?' * len(days))})", days)] if days else []
        _recent_cache.update(key=key, idx=np.array(idx, dtype=np.int64), days=len(days))
    return _recent_cache["idx"], _recent_cache["days"]


def get_model(user_id: int, force: bool = False) -> UserModel | None:
    """Cached model, retrained whenever the user's ratings (or the embedding store) changed."""
    with _lock:
        v = _version(user_id)
        m = _models.get(user_id)
        if m is not None and m.version == v and not force:
            return m
        m = train(user_id)
        if m is not None:
            _models[user_id] = m
            with db.tx() as c:
                c.execute("INSERT OR REPLACE INTO user_models (user_id, coef, intercept, scale, scale_neg, n_pos, n_neg,"
                          " n_random, trained_at) VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
                          (user_id, m.coef.tobytes(), m.intercept, m.scale, m.scale_neg, m.n_pos, m.n_neg, m.n_random))
        return m


def score_rows(user_id: int, emb_idx: list[int] | np.ndarray) -> np.ndarray | None:
    m = get_model(user_id)
    if m is None or len(emb_idx) == 0:
        return None
    return m.relevance(embed.load_matrix()[np.asarray(emb_idx, dtype=np.int64)])


# --------------------------------------------------------------------------------------------
# Active learning for onboarding: "stratified sampling, prioritizing papers near and above the
# recommender's decision boundary" (Sec. 3.2). Strata and proportions are our choice.
# --------------------------------------------------------------------------------------------
STRATA = (("above", 0.45), ("near", 0.40), ("explore", 0.15))


_survey_cache: dict = {"key": None}


def survey_rows() -> tuple[np.ndarray, np.ndarray]:
    """(emb_idx, citations) of the survey candidates: archive + top-cited survey pool."""
    q = "FROM papers WHERE (in_archive=1 OR in_survey=1) AND emb_idx IS NOT NULL"
    key = tuple(db.get().execute(f"SELECT COUNT(*), MAX(emb_idx), SUM(COALESCE(citations,0)) {q}").fetchone())
    if _survey_cache["key"] != key:
        rows = db.get().execute(f"SELECT emb_idx, COALESCE(citations,0) {q} ORDER BY emb_idx").fetchall()
        _survey_cache.update(key=key, idx=np.array([r[0] for r in rows], dtype=np.int64),
                             cit=np.array([r[1] for r in rows], dtype=np.int64))
    return _survey_cache["idx"], _survey_cache["cit"]


def _pick_cited(arr: np.ndarray, cit_of: dict, rng: np.random.Generator, frac: float = 0.05, k_min: int = 15) -> int:
    """Random pick among the most-cited candidates of a stratum (well-known papers are easier to judge)."""
    c = np.array([cit_of.get(int(i), 0) for i in arr])
    k = max(k_min, int(len(arr) * frac))
    top = arr[np.argsort(-c, kind="stable")[:k]]
    return int(rng.choice(top))


RECENT_DAYS = 30
RECENT_STRATA = [("above", 0.60), ("near", 0.30), ("explore", 0.10)]


def recent_rows(days: int = RECENT_DAYS) -> np.ndarray:
    """emb_idx of papers posted in the last `days` days (relative to the newest paper in the DB)."""
    newest = db.get().execute("SELECT MAX(substr(published,1,10)) FROM papers WHERE emb_idx IS NOT NULL").fetchone()[0]
    if not newest:
        return np.array([], dtype=np.int64)
    cutoff = (date.fromisoformat(newest) - timedelta(days=days)).isoformat()
    return np.array([r[0] for r in db.get().execute(
        "SELECT emb_idx FROM papers WHERE emb_idx IS NOT NULL AND substr(published,1,10) >= ? ORDER BY emb_idx",
        (cutoff,))], dtype=np.int64)


def next_to_rate(user_id: int, exclude: set[str] | None = None, rng: np.random.Generator | None = None,
                 model: UserModel | None = None, ratings=None, mode: str = "cited") -> tuple[str, str] | None:
    """Return (paper_id, stratum) of the next paper to show in the rating survey.

    mode="cited":  archive + top-cited survey pool; inside the chosen stratum a well-known (highly cited)
                   paper is shown — easy to judge.
    mode="recent": papers posted in the last 30 days; strata weighted towards the decision boundary's
                   positive side (60/30/10) and, inside a stratum, the most relevant ones first — refines
                   the model on what the digest will actually show."""
    rng = rng or np.random.default_rng()
    m = model or get_model(user_id)
    X = embed.load_matrix()
    pool, pool_cit = survey_rows()
    if mode == "recent":
        pool = recent_rows()
        pool_cit = np.zeros(len(pool), dtype=np.int64)
    cit_of = dict(zip(pool.tolist(), pool_cit.tolist()))
    ratings = ratings if ratings is not None else user_ratings(user_id)
    rated = np.array([r["emb_idx"] for r in ratings], dtype=np.int64)
    excl_idx = set()
    if exclude:
        q = f"SELECT emb_idx FROM papers WHERE id IN ({','.join('?' * len(exclude))})"
        excl_idx = {r[0] for r in db.get().execute(q, list(exclude)) if r[0] is not None}
    mask = ~np.isin(pool, rated)
    if excl_idx:
        mask &= ~np.isin(pool, list(excl_idx))
    cand = pool[mask]
    if len(cand) == 0:
        return None
    if m is None:
        pick = _pick_cited(cand, cit_of, rng)
        stratum = "explore"
    else:
        lg = m.logits(X[cand])
        order = np.argsort(-lg)
        above = cand[order[lg[order] > 0]][:300]
        below = cand[order[lg[order] <= 0]]
        near = below[:300]
        explore = below[300:]
        # Diversity: drop candidates nearly identical to something already rated.
        if len(rated):
            R = X[rated]
            R = R / (np.linalg.norm(R, axis=1, keepdims=True) + 1e-8)

            def diverse(arr):
                if len(arr) == 0:
                    return arr
                A = X[arr] / (np.linalg.norm(X[arr], axis=1, keepdims=True) + 1e-8)
                return arr[(A @ R.T).max(1) < 0.92]

            above, near = diverse(above), diverse(near)
        pools = {"above": above, "near": near, "explore": explore}
        strata = RECENT_STRATA if mode == "recent" else STRATA
        names = [s for s, _ in strata if len(pools[s])]
        p = np.array([w for s, w in strata if len(pools[s])])
        stratum = str(rng.choice(names, p=p / p.sum()))
        if mode == "recent":  # pools are sorted by relevance: most relevant (above) / closest to the boundary (near)
            arr = pools[stratum]
            pick = int(rng.choice(arr if stratum == "explore" else arr[:15]))
        else:
            pick = _pick_cited(pools[stratum], cit_of, rng)
    pid = db.get().execute("SELECT id FROM papers WHERE emb_idx=?", (pick,)).fetchone()[0]
    return pid, stratum


def similar(emb_idx: int, k: int = 10, restrict: np.ndarray | None = None) -> list[tuple[int, float]]:
    X = embed.load_matrix()
    q = X[emb_idx] / (np.linalg.norm(X[emb_idx]) + 1e-8)
    cand = restrict if restrict is not None else np.arange(len(X))
    A = X[cand]
    s = (A @ q) / (np.linalg.norm(A, axis=1) + 1e-8)
    top = np.argsort(-s)[: k + 1]
    return [(int(cand[i]), float(s[i])) for i in top if int(cand[i]) != emb_idx][:k]
