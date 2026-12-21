"""Citation counts from OpenAlex, used to show well-known papers in the onboarding survey.

* `update_counts()` looks up every arXiv paper by its arXiv DOI (10.48550/arXiv.<id>), 100 per request.
* `top_cited()` lists the most-cited arXiv papers per field (OpenAlex `primary_topic.field`), which are
  added as the survey pool: the archive itself only covers the last months and has few citations yet.

Without SR_OPENALEX_KEY all clients on the server's IP share a small free daily budget (~1000 requests);
one full update of ~26k papers plus the survey pool uses ~300 requests.
"""
from __future__ import annotations

import logging
import os
import re
import time

import requests

from .. import config

log = logging.getLogger(__name__)
API = "https://api.openalex.org"
ARXIV_SOURCE = "S4306400194"  # the arXiv repository in OpenAlex

# OpenAlex field id -> how many top-cited arXiv papers to take (roughly the archive's field mix)
FIELD_QUOTAS = {
    17: 2400,  # Computer Science
    31: 700,   # Physics and Astronomy
    26: 550,   # Mathematics (incl. statistics)
    22: 300,   # Engineering
    27: 200,   # Medicine
    13: 120,   # Biochemistry, Genetics and Molecular Biology
    28: 80,    # Neuroscience
    20: 80,    # Economics, Econometrics and Finance
    18: 40,    # Decision Sciences
    19: 50,    # Earth and Planetary Sciences
    25: 50,    # Materials Science
    16: 50,    # Chemistry
    32: 30,    # Psychology
    33: 30,    # Social Sciences
}


class BudgetExhausted(RuntimeError):
    pass


def budget_left() -> int:
    """Requests left in today's OpenAlex budget (from the last response's x-ratelimit-remaining)."""
    from .. import db

    v = db.kv_get("openalex_remaining")
    reset = float(db.kv_get("openalex_reset_at") or 0)
    if v is None or time.time() > reset:
        return 10 ** 6  # unknown / reset since: assume available, the next response updates it
    return int(v)


def _get(path: str, params: dict, retries: int = 4) -> dict:
    from .. import db

    key = os.environ.get("SR_OPENALEX_KEY")
    if key:
        params = {**params, "api_key": key}
    if budget_left() <= 0:
        raise BudgetExhausted("OpenAlex daily budget used up")
    for attempt in range(retries):
        r = requests.get(API + path, params=params, timeout=60, headers={"User-Agent": config.HTTP_UA})
        if "x-ratelimit-remaining" in r.headers:
            db.kv_set("openalex_remaining", r.headers["x-ratelimit-remaining"])
            db.kv_set("openalex_reset_at", str(time.time() + float(r.headers.get("x-ratelimit-reset", 3600))))
        if r.status_code == 200:
            return r.json()
        if r.status_code in (402, 403) or (r.status_code == 429 and budget_left() <= 0):
            raise BudgetExhausted(f"OpenAlex HTTP {r.status_code}")
        log.warning("OpenAlex HTTP %s (attempt %d)", r.status_code, attempt + 1)
        if r.status_code in (429, 500, 502, 503):
            time.sleep(5 * 2 ** attempt)
            continue
        break
    raise RuntimeError(f"OpenAlex failed: HTTP {r.status_code} {r.text[:200]}")


_ABS = re.compile(r"arxiv\.org/abs/(.+?)(?:v\d+)?/?$", re.I)


def _arxiv_id(w: dict) -> str | None:
    doi = (w.get("doi") or "").lower()
    if "10.48550/arxiv." in doi:
        return doi.split("10.48550/arxiv.")[-1]
    for loc in w.get("locations") or []:
        m = _ABS.search(loc.get("landing_page_url") or "")
        if m:
            return m.group(1).lower()
    return None


def counts_for(arxiv_ids: list[str]) -> dict[str, int]:
    """arXiv id -> OpenAlex cited_by_count (ids OpenAlex doesn't know are left out)."""
    out: dict[str, int] = {}
    for i in range(0, len(arxiv_ids), 100):
        chunk = arxiv_ids[i:i + 100]
        d = _get("/works", {"filter": "doi:" + "|".join(f"10.48550/arxiv.{a}" for a in chunk),
                            "per-page": 100, "select": "doi,cited_by_count"})
        for w in d.get("results", []):
            a = _arxiv_id(w)
            if a:
                out[a] = w.get("cited_by_count") or 0
    return out


def top_cited(min_year: int = 2012) -> list[tuple[str, int]]:
    """(arXiv id, citations) of the most-cited arXiv papers per field, FIELD_QUOTAS papers each."""
    seen: dict[str, int] = {}
    for field, n in FIELD_QUOTAS.items():
        page, got = 1, 0
        while got < n and page <= 50:  # plain paging (cursor paging needs an API key)
            d = _get("/works", {
                "filter": f"locations.source.id:{ARXIV_SOURCE},primary_topic.field.id:{field},publication_year:>{min_year - 1}",
                "sort": "cited_by_count:desc", "per-page": 200, "page": page,
                "select": "doi,cited_by_count,locations"})
            res = d.get("results", [])
            for w in res:
                a = _arxiv_id(w)
                if a and a not in seen and got < n:
                    seen[a] = w.get("cited_by_count") or 0
                    got += 1
            if len(res) < 200:
                break
            page += 1
        log.info("field %s: %d papers", field, got)
    return sorted(seen.items(), key=lambda x: -x[1])


def work_authorships(arxiv_ids: list[str]) -> dict[str, list[dict]]:
    """arXiv id -> [{name, author_id, position}] from OpenAlex works (OpenAlex's own author disambiguation)."""
    out: dict[str, list[dict]] = {}
    for i in range(0, len(arxiv_ids), 100):
        chunk = arxiv_ids[i:i + 100]
        d = _get("/works", {"filter": "doi:" + "|".join(f"10.48550/arxiv.{a}" for a in chunk),
                            "per-page": 100, "select": "doi,authorships"})
        for w in d.get("results", []):
            a = _arxiv_id(w)
            if a:
                out[a] = [{"name": x.get("raw_author_name") or (x.get("author") or {}).get("display_name") or "",
                           "author_id": ((x.get("author") or {}).get("id") or "").rsplit("/", 1)[-1], "position": k}
                          for k, x in enumerate(w.get("authorships") or [])]
    return out


def author_counts(author_ids: list[str]) -> dict[str, tuple[str, int]]:
    """OpenAlex author id -> (display name, total citations)."""
    out: dict[str, tuple[str, int]] = {}
    for i in range(0, len(author_ids), 100):
        chunk = author_ids[i:i + 100]
        d = _get("/authors", {"filter": "openalex:" + "|".join(chunk), "per-page": 100,
                              "select": "id,display_name,cited_by_count"})
        for a in d.get("results", []):
            out[a["id"].rsplit("/", 1)[-1]] = (a.get("display_name") or "", a.get("cited_by_count") or 0)
    return out
