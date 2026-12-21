"""Synthetic users: does the Scholar-Inbox recommender recover a hidden preference?

Each persona has a hidden interest defined by text rules over title+abstract (+ arXiv category);
the rules never look at embeddings, so the evaluation is not circular. A simulated user
  1. registers 5 "own / tracked-author" seed papers (oracle positives from the archive),
  2. answers the 25-paper onboarding survey chosen by active learning (5% label noise),
and the trained model ranks the papers of held-out digest days (not in the archive).
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from sklearn.metrics import roc_auc_score

from . import config, db, embed, recommender

log = logging.getLogger(__name__)


@dataclass
class Persona:
    key: str
    name: str
    description: str
    pattern: str
    cats: tuple[str, ...] = ()
    must: str | None = None

    def match(self, title: str, abstract: str, cats: list[str]) -> bool:
        t = f"{title} {abstract}"
        if not re.search(self.pattern, t, re.I):
            return False
        if self.must and not re.search(self.must, t, re.I):
            return False
        if self.cats and not any(c.startswith(self.cats) for c in cats):
            return False
        return True


PERSONAS = [
    Persona("video", "Video generation", "video diffusion / text-to-video / world models",
            r"video (generation|diffusion|synthesis|generative|generator|world model)|text-to-video|image-to-video|video world model"),
    Persona("llmreason", "LLM reasoning & RL", "reasoning LLMs, chain-of-thought, RL post-training",
            r"reasoning|chain[- ]of[- ]thought|GRPO|RLVR|test-time scaling|reinforcement learning with verifiable",
            must=r"\bLLMs?\b|language models?"),
    Persona("medimg", "Medical image analysis", "MRI / CT / pathology image analysis",
            r"\bMRI\b|\bCT\b|computed tomography|histopatholog|whole[- ]slide|medical imag|radiolog|ultrasound imag"),
    Persona("qec", "Quantum computing", "quantum error correction, fault tolerance, quantum circuits",
            r"error[- ]correct|surface code|logical qubit|fault[- ]tolerant|quantum circuit|variational quantum|qubit",
            cats=("quant-ph",)),
    Persona("robot", "Robot manipulation", "manipulation, grasping, vision-language-action policies",
            r"manipulation|grasp|vision-language-action|\bVLA\b|dexterous|bimanual", cats=("cs.RO",)),
    Persona("3d", "3D reconstruction", "Gaussian splatting, NeRF, novel-view synthesis",
            r"gaussian splatting|\b3DGS\b|\bNeRF\b|neural radiance|3D reconstruction|novel[- ]view synthesis"),
    Persona("cosmo", "Cosmology & galaxies", "galaxies, dark matter, CMB",
            r"galax|cosmolog|dark matter|dark energy|\bCMB\b|cosmic microwave", cats=("astro-ph", "gr-qc", "hep")),
    Persona("diffusion", "Generative modelling theory", "diffusion / flow-matching / consistency models",
            r"diffusion models?|score-based|flow matching|consistency models?|rectified flow", cats=("cs.LG", "stat.ML", "cs.CV")),
]


def _load():
    rows = db.get().execute("SELECT id, title, abstract, categories, emb_idx, in_archive, digest_date, primary_category "
                            "FROM papers WHERE emb_idx IS NOT NULL").fetchall()
    return rows


def oracle(persona: Persona, rows) -> np.ndarray:
    return np.array([persona.match(r["title"], r["abstract"], json.loads(r["categories"] or "[]")) for r in rows])


def ndcg_at(y_sorted: np.ndarray, k: int) -> float:
    g = y_sorted[:k].astype(float)
    disc = 1 / np.log2(np.arange(2, k + 2))
    dcg = (g * disc[: len(g)]).sum()
    ideal = np.sort(y_sorted)[::-1][:k].astype(float)
    idcg = (ideal * disc[: len(ideal)]).sum()
    return float(dcg / idcg) if idcg > 0 else float("nan")


def evaluate_scores(scores: np.ndarray, y: np.ndarray, days: np.ndarray) -> dict:
    out = {"auc": [], "p10": [], "ndcg20": [], "prec_shown": [], "recall_shown": [], "n_shown": []}
    for d in np.unique(days):
        m = days == d
        s, t = scores[m], y[m]
        if t.sum() == 0 or t.sum() == len(t):
            continue
        order = np.argsort(-s, kind="stable")
        out["auc"].append(roc_auc_score(t, s))
        out["p10"].append(t[order[:10]].mean())
        out["ndcg20"].append(ndcg_at(t[order], 20))
        shown = s >= 0
        out["n_shown"].append(int(shown.sum()))
        out["prec_shown"].append(float(t[shown].mean()) if shown.any() else float("nan"))
        out["recall_shown"].append(float(t[shown].sum() / t.sum()))
    return {k: float(np.nanmean(v)) if v else None for k, v in out.items()}


def simulate_user(persona: Persona, rows, y_all: np.ndarray, rng: np.random.Generator, n_seed: int = 5,
                  n_survey: int = 25, strategy: str = "active", noise: float = 0.05, checkpoints=(),
                  eval_fn=None) -> tuple[list[dict], dict]:
    arch = np.array([r["in_archive"] == 1 for r in rows])
    emb = np.array([r["emb_idx"] for r in rows])
    pos_arch = np.where(arch & y_all)[0]
    seeds = rng.choice(pos_arch, size=min(n_seed, len(pos_arch)), replace=False)
    ratings = [{"emb_idx": int(emb[i]), "rating": 1, "origin": "seed"} for i in seeds]
    by_emb = {int(e): i for i, e in enumerate(emb)}
    arch_idx = np.where(arch)[0]
    curve = {}
    rated = {int(emb[i]) for i in seeds}
    model = recommender.train(-1, ratings=ratings, seed=int(rng.integers(1 << 30)))
    if 0 in checkpoints and eval_fn:
        curve[0] = eval_fn(model)
    for t in range(1, n_survey + 1):
        if strategy == "active":
            nxt = recommender.next_to_rate(-1, rng=rng, model=model, ratings=ratings)
            e = db.get().execute("SELECT emb_idx FROM papers WHERE id=?", (nxt[0],)).fetchone()[0]
            i = by_emb[e]
        else:
            while True:
                i = int(rng.choice(arch_idx))
                if int(emb[i]) not in rated:
                    break
        rated.add(int(emb[i]))
        lab = bool(y_all[i]) ^ (rng.random() < noise)
        ratings.append({"emb_idx": int(emb[i]), "rating": 1 if lab else -1, "origin": "onboarding"})
        model = recommender.train(-1, ratings=ratings, seed=int(rng.integers(1 << 30))) or model
        if t in checkpoints and eval_fn:
            curve[t] = eval_fn(model)
    return ratings, {"model": model, "curve": curve}


def run(repeats: int = 3, out_path=None) -> dict:
    t0 = time.time()
    rows = _load()
    X = embed.load_matrix()
    arch = np.array([r["in_archive"] == 1 for r in rows])
    days_all = np.array([r["digest_date"] or "" for r in rows])
    ev = (~arch) & (days_all != "")
    ev_idx = np.where(ev)[0]
    Xe = X[[rows[i]["emb_idx"] for i in ev_idx]]
    days = days_all[ev_idx]
    cats_e = [json.loads(rows[i]["categories"] or "[]") for i in ev_idx]
    methods = ["Active learning (seeds+25)", "Random survey (seeds+25)", "Seeds only (5)", "Category match", "Random ranking"]
    checkpoints = (0, 5, 10, 15, 20, 25)
    res = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "methods": methods, "personas": [],
           "protocol": (f"{len(PERSONAS)} synthetic personas × {repeats} repeats. Each user registers 5 seed papers and answers a "
                        "25-paper survey (5% label noise); the model (GTE-Large→PCA-256, weighted LR, C=0.1, V=0.8, S=5, 5k random "
                        f"negatives) ranks {len(ev_idx):,} papers from {len(np.unique(days))} held-out digest days. Metrics are averaged per day: "
                        "ROC-AUC, precision@10, nDCG@20 (×100). Ground truth = hidden text rules, never the embeddings.")}
    curves = {"Active learning": {c: [] for c in checkpoints}, "Random survey": {c: [] for c in checkpoints}}
    for persona in PERSONAS:
        y_all = oracle(persona, rows)
        y = y_all[ev_idx]
        per = {m: [] for m in methods}
        for rep in range(repeats):
            rng = np.random.default_rng(1000 * rep + sum(map(ord, persona.key)) % 1000)

            def ev_model(m):
                return evaluate_scores(m.logits(Xe), y, days)["auc"]

            for strat, label in (("active", "Active learning"), ("random", "Random survey")):
                ratings, info = simulate_user(persona, rows, y_all, np.random.default_rng(rng.integers(1 << 30)),
                                              strategy=strat, checkpoints=checkpoints, eval_fn=ev_model)
                m = info["model"]
                per[methods[0] if strat == "active" else methods[1]].append(evaluate_scores(m.logits(Xe), y, days))
                for c, v in info["curve"].items():
                    curves[label][c].append(v)
                if strat == "active":
                    seeds_only = recommender.train(-1, ratings=[r for r in ratings if r["origin"] == "seed"], seed=rep)
                    per[methods[2]].append(evaluate_scores(seeds_only.logits(Xe), y, days))
                    seed_cats = {rows_c for r in ratings if r["origin"] == "seed"
                                 for rows_c in [db.get().execute("SELECT primary_category FROM papers WHERE emb_idx=?", (r["emb_idx"],)).fetchone()[0]]}
                    cm = np.array([len(seed_cats & set(c)) for c in cats_e], dtype=float) + rng.random(len(cats_e)) * 1e-3
                    per[methods[3]].append(evaluate_scores(cm, y, days))
            per[methods[4]].append(evaluate_scores(rng.random(len(ev_idx)), y, days))
        agg = {m: {k: float(np.nanmean([d[k] if d[k] is not None else np.nan for d in v])) for k in v[0]} for m, v in per.items()}
        res["personas"].append({"key": persona.key, "name": persona.name, "description": persona.description,
                                "pos_rate_per_day": round(float(y.sum()) / max(1, len(np.unique(days))), 1),
                                "results": agg})
        log.info("%s: %s", persona.name, {m: round(a["auc"], 3) for m, a in agg.items()})
    res["mean"] = {m: {k: float(np.mean([p["results"][m][k] for p in res["personas"]])) for k in res["personas"][0]["results"][m]}
                   for m in methods}
    res["learning_curve"] = {"x": list(checkpoints),
                             "series": {k: [float(np.mean(v[c])) for c in checkpoints] for k, v in curves.items()}}
    res["notes"] = [
        "Active learning = stratified sampling of survey papers above (45%), near (40%) and far below (15%) the decision boundary; the model is retrained after every answer.",
        "'Shown' = relevance ≥ 0 (above the decision boundary), the default digest threshold. prec/recall of shown papers are in results.json.",
        "Category match ranks by overlap between the paper's arXiv categories and the seed papers' primary categories.",
        f"Runtime {time.time() - t0:.0f}s.",
    ]
    out = out_path or (config.DATA_DIR / "eval" / "results.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    def clean(x):  # NaN is not valid JSON for browsers
        if isinstance(x, float) and x != x:
            return None
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items()}
        if isinstance(x, list):
            return [clean(v) for v in x]
        return x

    out.write_text(json.dumps(clean(res), indent=1))
    log.info("wrote %s", out)
    return res


# ----------------------------------------------------------------------------- demo accounts
DEMO_PASSWORD = "demo1234"


def create_demo_users(n_reads: int = 12) -> list[str]:
    """One synthetic account per persona (onboarded via the simulated protocol) + reads/likes for Trending."""
    from .api import hash_pw

    rows = _load()
    days = sorted({r["digest_date"] for r in rows if r["digest_date"]})
    X = embed.load_matrix()
    made = []
    for k, persona in enumerate(PERSONAS):
        email = f"demo-{persona.key}@example.com"
        c = db.get()
        old = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if old:
            with db.tx() as t:
                for tb in ("ratings", "reads", "bookmarks", "digest_items", "tracked_authors", "sessions", "user_models", "emails"):
                    t.execute(f"DELETE FROM {tb} WHERE user_id=?", (old[0],))
                t.execute("DELETE FROM users WHERE id=?", (old[0],))
        with db.tx() as t:
            uid = t.execute("INSERT INTO users (email, name, password_hash, onboarding_step, is_synthetic, email_days) "
                            "VALUES (?,?,?,?,1,'[0,1,2,3,4]')",
                            (email, f"Demo · {persona.name}", hash_pw(DEMO_PASSWORD), "done")).lastrowid
        y_all = oracle(persona, rows)
        ratings, info = simulate_user(persona, rows, y_all, np.random.default_rng(k))
        emb2id = {r["emb_idx"]: r["id"] for r in rows}
        with db.tx() as t:
            base = datetime.utcnow() - timedelta(days=9)
            for j, r in enumerate(ratings):
                t.execute("INSERT OR REPLACE INTO ratings (user_id, paper_id, rating, origin, created_at) VALUES (?,?,?,?,?)",
                          (uid, emb2id[r["emb_idx"]], r["rating"], r["origin"], (base + timedelta(minutes=j)).strftime("%Y-%m-%d %H:%M:%S")))
        m = recommender.get_model(uid, force=True)
        # reading behaviour on recent digest days -> Trending
        rng = np.random.default_rng(100 + k)
        id2row = {r["id"]: i for i, r in enumerate(rows)}
        for d in days[-6:]:
            day_rows = [r for r in rows if r["digest_date"] == d]
            if not day_rows:
                continue
            sc = m.relevance(X[[r["emb_idx"] for r in day_rows]])
            top = np.argsort(-sc)[:n_reads]
            ts = datetime.fromisoformat(d) + timedelta(hours=int(rng.integers(1, 12)))
            ts = min(ts, datetime.utcnow() - timedelta(minutes=5))
            with db.tx() as t:
                for j in top:
                    pid = day_rows[j]["id"]
                    t.execute("INSERT INTO reads (user_id, paper_id, created_at) VALUES (?,?,?)", (uid, pid, ts.strftime("%Y-%m-%d %H:%M:%S")))
                    if y_all[id2row[pid]] and rng.random() < 0.5:
                        t.execute("INSERT OR IGNORE INTO ratings (user_id, paper_id, rating, origin, created_at) VALUES (?,?,1,'digest',?)",
                                  (uid, pid, ts.strftime("%Y-%m-%d %H:%M:%S")))
        made.append(email)
        log.info("demo user %s (%d ratings)", email, len(ratings))
    return made
