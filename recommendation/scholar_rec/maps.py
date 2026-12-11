"""Scholar Maps: t-SNE of the paper embeddings (Scholar Inbox Fig. 2) + hierarchical LLM labels.

The archive is embedded with openTSNE; papers added later (daily batches, user seeds) are placed
into the existing map with `TSNEEmbedding.transform`, so the map stays stable over time.
"""
from __future__ import annotations

import json
import logging
import os
import pickle
import zlib
from datetime import datetime, timedelta
from collections import Counter, defaultdict

import numpy as np

from . import config, db, embed

log = logging.getLogger(__name__)
MAP_JSON = config.DATA_DIR / "map.json"
_cache: dict = {"mtime": None, "payload": None}


def fit(perplexity: float = 30.0, n_jobs: int = 16) -> None:
    from openTSNE import TSNE

    X = embed.load_matrix()
    rows = db.get().execute("SELECT id, emb_idx FROM papers WHERE in_archive=1 AND emb_idx IS NOT NULL").fetchall()
    idx = np.array([r["emb_idx"] for r in rows])
    log.info("t-SNE on %d archive papers", len(idx))
    tsne = TSNE(perplexity=perplexity, metric="cosine", n_jobs=n_jobs, random_state=0, verbose=False)
    emb = tsne.fit(X[idx])
    with open(config.TSNE_PATH, "wb") as f:
        pickle.dump(emb, f)
    Y = np.asarray(emb)
    with db.tx() as c:
        c.executemany("UPDATE papers SET map_x=?, map_y=? WHERE id=?",
                      [(float(Y[i, 0]), float(Y[i, 1]), r["id"]) for i, r in enumerate(rows)])
    with db.tx() as c:
        c.execute("UPDATE papers SET map_x=NULL, map_y=NULL WHERE in_archive=0")
    place_new()


def place_new(batch: int = 5000) -> int:
    if not config.TSNE_PATH.exists():
        return 0
    rows = db.get().execute("SELECT id, emb_idx FROM papers WHERE map_x IS NULL AND emb_idx IS NOT NULL").fetchall()
    if not rows:
        return 0
    with open(config.TSNE_PATH, "rb") as f:
        emb = pickle.load(f)
    X = embed.load_matrix()
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        Y = np.asarray(emb.transform(X[[r["emb_idx"] for r in part]]))
        with db.tx() as c:
            c.executemany("UPDATE papers SET map_x=?, map_y=? WHERE id=?",
                          [(float(Y[j, 0]), float(Y[j, 1]), r["id"]) for j, r in enumerate(part)])
    log.info("placed %d new papers on the map", len(rows))
    invalidate()
    return len(rows)


def invalidate() -> None:
    if MAP_JSON.exists():
        MAP_JSON.unlink()
    _cache["payload"] = None


PALETTE = {
    "Astronomy": "#22d3ee", "Biology": "#a3e635", "Chemistry": "#f87171", "Computer Science": "#2dd4bf",
    "Earth Science": "#d6d3d1", "Economics": "#f472b6", "Electrical Engineering": "#e879f9",
    "Engineering": "#cbd5e1", "Finance": "#fb7185", "Linguistics": "#fb923c", "Materials Science": "#60a5fa",
    "Mathematics": "#a78bfa", "Medicine": "#facc15", "Neuroscience": "#bef264", "Philosophy": "#fda4af",
    "Physics": "#38bdf8", "Psychology": "#fbbf24", "Sociology": "#f9a8d4", "Statistics": "#c084fc", "Other": "#9ca3af",
}


def _anchor(pts: np.ndarray) -> tuple[float, float]:
    """Label position: the member point nearest to the densest region of the group.

    Groups such as 'Medicine' are scattered over the map; their median would land in empty space,
    so we smooth a 2-D histogram of the members and pick its peak.
    """
    if len(pts) < 8:
        med = np.median(pts, axis=0)
    else:
        nb = 24
        H, xe, ye = np.histogram2d(pts[:, 0], pts[:, 1], bins=nb)
        K = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], float)
        Hp = np.pad(H, 1)
        Hs = sum(K[i, j] * Hp[i:i + nb, j:j + nb] for i in range(3) for j in range(3))
        bx, by = np.unravel_index(int(np.argmax(Hs)), Hs.shape)
        med = np.array([(xe[bx] + xe[bx + 1]) / 2, (ye[by] + ye[by + 1]) / 2])
    i = int(np.argmin(((pts - med) ** 2).sum(1)))
    return float(pts[i, 0]), float(pts[i, 1])


def payload() -> dict:
    """Map payload; cached in memory and on disk. Other processes invalidate it by deleting map.json."""
    if MAP_JSON.exists():
        mt = MAP_JSON.stat().st_mtime
        if _cache["payload"] is not None and _cache["mtime"] == mt:
            return _cache["payload"]
        _cache["payload"], _cache["mtime"] = json.loads(MAP_JSON.read_text()), mt
        return _cache["payload"]
    rows = db.get().execute(
        "SELECT id, title, published, field, subfield, sub_subfield, method, map_x, map_y, in_archive, digest_date "
        "FROM papers WHERE map_x IS NOT NULL ORDER BY rowid").fetchall()
    fields = sorted({r["field"] or "Other" for r in rows}, key=lambda f: (f == "Other", f))
    fidx = {f: i for i, f in enumerate(fields)}
    subs = Counter((r["field"] or "Other", r["subfield"]) for r in rows if r["subfield"])
    sub_list = [k for k, n in subs.most_common() if n >= 3]
    sidx = {k: i for i, k in enumerate(sub_list)}
    pts = {"id": [], "x": [], "y": [], "f": [], "s": [], "t": [], "y0": []}
    groups_f, groups_s, groups_ss = defaultdict(list), defaultdict(list), defaultdict(list)
    # The browser draws at most MAP_MAX_POINTS points (the DB keeps growing): recent digest papers, the
    # survey pool and every rated paper are always drawn, the rest is a stable hash sample. Labels and
    # the hierarchy still use all papers.
    max_pts = int(os.environ.get("SR_MAP_MAX_POINTS", 80000))
    must: set[str] = set()
    if len(rows) > max_pts:
        recent = (datetime.utcnow() - timedelta(days=30)).strftime("%Y-%m-%d")
        must = {r[0] for r in db.get().execute(
            "SELECT id FROM papers WHERE map_x IS NOT NULL AND (digest_date>=? OR in_survey=1) "
            "UNION SELECT paper_id FROM ratings", (recent,))}
    frac = max(0.0, (max_pts - len(must)) / max(1, len(rows) - len(must)))
    for r in rows:
        f = r["field"] or "Other"
        x, y = round(r["map_x"], 3), round(r["map_y"], 3)
        if len(rows) <= max_pts or r["id"] in must or zlib.crc32(r["id"].encode()) / 2**32 < frac:
            pts["id"].append(r["id"])
            pts["x"].append(x)
            pts["y"].append(y)
            pts["f"].append(fidx[f])
            pts["s"].append(sidx.get((f, r["subfield"]), -1))
            pts["t"].append(r["title"])
            pts["y0"].append((r["published"] or "")[:10])
        groups_f[f].append((x, y))
        if r["subfield"]:
            groups_s[(f, r["subfield"])].append((x, y))
            if r["sub_subfield"]:
                groups_ss[(f, r["subfield"], r["sub_subfield"])].append((x, y))
    labels = []
    for f, p in groups_f.items():
        if len(p) >= 15 and f != "Other":
            x, y = _anchor(np.array(p))
            labels.append({"level": 0, "text": f, "x": x, "y": y, "n": len(p), "field": f})
    for (f, s), p in groups_s.items():
        if len(p) >= 12:
            x, y = _anchor(np.array(p))
            labels.append({"level": 1, "text": s, "x": x, "y": y, "n": len(p), "field": f})
    for (f, s, ss), p in groups_ss.items():
        if len(p) >= 6:
            x, y = _anchor(np.array(p))
            labels.append({"level": 2, "text": ss, "x": x, "y": y, "n": len(p), "field": f, "parent": s})
    # hierarchy for the side panel: field -> subfield -> sub_subfield (counts)
    tree: dict = {}
    for (f, s, ss), p in groups_ss.items():
        tree.setdefault(f, {}).setdefault(s, {})[ss] = len(p)
    for (f, s), p in groups_s.items():
        tree.setdefault(f, {}).setdefault(s, {})
    hierarchy = [{
        "field": f, "n": len(groups_f[f]), "color": PALETTE.get(f, "#9ca3af"),
        "subfields": sorted([{"name": s, "n": len(groups_s[(f, s)]),
                              "children": sorted([{"name": k, "n": v} for k, v in ch.items()], key=lambda d: -d["n"])}
                             for s, ch in tree.get(f, {}).items()], key=lambda d: -d["n"]),
    } for f in fields]
    out = {"fields": fields, "colors": [PALETTE.get(f, "#9ca3af") for f in fields],
           "subfields": [s for (_, s) in sub_list], "points": pts, "labels": labels, "hierarchy": hierarchy}
    tmp = MAP_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False))
    tmp.replace(MAP_JSON)
    _cache["payload"], _cache["mtime"] = out, MAP_JSON.stat().st_mtime
    return out
