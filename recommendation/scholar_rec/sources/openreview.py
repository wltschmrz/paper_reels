"""OpenReview API v2 client.

Anonymous bulk queries on /notes are blocked by a bot challenge (HTTP 403 ChallengeRequiredError)
as of Dec 2026, so venue crawling needs an OpenReview account (SR_OPENREVIEW_USER / _PASSWORD).
Without credentials the source is skipped. `search()` uses the public /notes/search endpoint,
which works anonymously but is rate-limited (HTTP 429).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests

from .. import config

log = logging.getLogger(__name__)
_token: dict = {"v": None, "t": 0.0}


class OpenReviewUnavailable(RuntimeError):
    pass


def _headers() -> dict:
    h = {"User-Agent": config.HTTP_UA}
    if config.OPENREVIEW_USER and config.OPENREVIEW_PASSWORD:
        if not _token["v"] or time.time() - _token["t"] > 3600:
            r = requests.post(f"{config.OPENREVIEW_API}/login", timeout=30, headers=h,
                              json={"id": config.OPENREVIEW_USER, "password": config.OPENREVIEW_PASSWORD})
            if r.status_code != 200:
                raise OpenReviewUnavailable(f"login failed: HTTP {r.status_code}")
            _token.update(v=r.json()["token"], t=time.time())
        h["Authorization"] = f"Bearer {_token['v']}"
    return h


def _get(path: str, params: dict, retries: int = 4) -> dict:
    for attempt in range(retries):
        r = requests.get(f"{config.OPENREVIEW_API}{path}", params=params, headers=_headers(), timeout=60)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code == 403:
            raise OpenReviewUnavailable("OpenReview requires a challenge/login for this query "
                                        "(set SR_OPENREVIEW_USER / SR_OPENREVIEW_PASSWORD)")
        raise OpenReviewUnavailable(f"HTTP {r.status_code}: {r.text[:200]}")
    raise OpenReviewUnavailable("rate limited")


def _val(c: dict, k: str):
    v = c.get(k)
    return v.get("value") if isinstance(v, dict) else v


def to_paper(n: dict) -> dict | None:
    c = n.get("content", {})
    title, abstract = _val(c, "title"), _val(c, "abstract")
    if not title or not abstract:
        return None
    ts = n.get("pdate") or n.get("odate") or n.get("cdate") or 0
    when = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat() if ts else None
    fid = n.get("forum") or n["id"]
    return {
        "id": f"openreview:{fid}", "source": "openreview", "source_id": fid, "version": "",
        "title": " ".join(title.split()), "abstract": " ".join(abstract.split()),
        "authors": _val(c, "authors") or [], "published": when, "updated": when,
        "primary_category": "", "categories": [], "comment": "", "journal_ref": "",
        "venue": _val(c, "venue") or (n.get("domain") or "OpenReview"),
        "url": f"https://openreview.net/forum?id={fid}", "pdf_url": f"https://openreview.net/pdf?id={fid}",
        "keywords_author": _val(c, "keywords") or [],
    }


def venue_submissions(venue: str, since_ms: int | None = None, limit: int = 100000) -> list[dict]:
    """All public submissions of a venue (e.g. 'ICLR.cc/2027/Conference'), optionally created after since_ms."""
    if not (config.OPENREVIEW_USER and config.OPENREVIEW_PASSWORD):
        raise OpenReviewUnavailable("no OpenReview credentials configured")
    out, offset = [], 0
    while len(out) < limit:
        params = {"invitation": f"{venue}/-/Submission", "limit": 1000, "offset": offset, "sort": "cdate:desc"}
        if since_ms:
            params["mintcdate"] = since_ms
        d = _get("/notes", params)
        notes = d.get("notes", [])
        out += [p for p in (to_paper(n) for n in notes) if p]
        if len(notes) < 1000:
            break
        offset += 1000
        time.sleep(1)
    return out


def search(term: str, venue_group: str | None = None, limit: int = 20) -> list[dict]:
    params = {"term": term, "source": "forum", "limit": limit}
    if venue_group:
        params["group"] = venue_group
    d = _get("/notes/search", params)
    return [p for p in (to_paper(n) for n in d.get("notes", [])) if p]
