"""arXiv API client (Atom feed) with the 3-second politeness delay."""
from __future__ import annotations

import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Iterator

import requests

from .. import config

log = logging.getLogger(__name__)
NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
      "os": "http://a9.com/-/spec/opensearch/1.1/"}
_lock = threading.Lock()
_last = [0.0]


def _get(params: dict, retries: int = 6) -> ET.Element:
    for attempt in range(retries):
        with _lock:  # single connection, >=3 s between requests
            wait = _last[0] + config.ARXIV_DELAY_S - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                r = requests.get(config.ARXIV_API, params=params, timeout=90,
                                 headers={"User-Agent": config.HTTP_UA})
            finally:
                _last[0] = time.time()
        if r.status_code == 200:
            return ET.fromstring(r.content)
        log.warning("arXiv HTTP %s (attempt %d)", r.status_code, attempt + 1)
        time.sleep(min(15 * 2 ** attempt, 240))  # 429/503 bursts last minutes: back off exponentially
    raise RuntimeError(f"arXiv API failed for {params}")


def _text(el, path):
    x = el.find(path, NS)
    return " ".join(x.text.split()) if x is not None and x.text else ""


def parse_entry(e: ET.Element) -> dict:
    abs_url = _text(e, "a:id")
    m = re.search(r"abs/(.+?)(v\d+)?$", abs_url)
    aid, ver = (m.group(1), m.group(2) or "") if m else (abs_url, "")
    cats = [c.get("term") for c in e.findall("a:category", NS)]
    prim = e.find("arxiv:primary_category", NS)
    return {
        "id": f"arxiv:{aid}",
        "source": "arxiv",
        "source_id": aid,
        "version": ver,
        "title": _text(e, "a:title"),
        "abstract": _text(e, "a:summary"),
        "authors": [_text(a, "a:name") for a in e.findall("a:author", NS)],
        "published": _text(e, "a:published"),
        "updated": _text(e, "a:updated"),
        "primary_category": prim.get("term") if prim is not None else (cats[0] if cats else ""),
        "categories": cats,
        "comment": _text(e, "arxiv:comment"),
        "journal_ref": _text(e, "arxiv:journal_ref"),
        "venue": "arXiv",
        "url": f"https://arxiv.org/abs/{aid}",
        "pdf_url": f"https://arxiv.org/pdf/{aid}",
    }


def search(query: str, max_results: int = 100, sort_by: str = "submittedDate", order: str = "descending",
           page_size: int = 200) -> Iterator[dict]:
    """Yield entries for a search_query, paginating until max_results or exhaustion."""
    start, got, empty_retry = 0, 0, 0
    total = None
    while got < max_results:
        n = min(page_size, max_results - got)
        root = _get({"search_query": query, "start": start, "max_results": n,
                     "sortBy": sort_by, "sortOrder": order})
        if total is None:
            total = int(_text(root, "os:totalResults") or 0)
        entries = root.findall("a:entry", NS)
        if not entries:
            # arXiv occasionally returns an empty page mid-pagination; retry a few times
            if start < (total or 0) and empty_retry < 3:
                empty_retry += 1
                time.sleep(5)
                continue
            break
        empty_retry = 0
        for e in entries:
            p = parse_entry(e)
            if p["title"] and p["abstract"]:
                yield p
                got += 1
        start += len(entries)
        if total is not None and start >= total:
            break


def by_ids(ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), 100):
        root = _get({"id_list": ",".join(ids[i:i + 100]), "max_results": 100})
        out += [parse_entry(e) for e in root.findall("a:entry", NS)]
    return [p for p in out if p["title"]]


def submitted_between(d0: date, d1: date, category: str | None = None, max_results: int = 20000,
                      categories: list[str] | None = None) -> Iterator[dict]:
    """All papers whose v1 submission date (UTC) lies in [d0, d1] (inclusive), optionally only those listed
    (primary or cross-list) in `category` or any of `categories`."""
    q = f"submittedDate:[{d0:%Y%m%d}0000 TO {d1:%Y%m%d}2359]"
    if category:
        q = f"cat:{category} AND {q}"
    elif categories:
        q = "(" + " OR ".join(f"cat:{c}" for c in categories) + f") AND {q}"
    yield from search(q, max_results=max_results)


STOPWORDS = set("""a an and are as at be but by for from has have in into is it its of on or over that the their
this to under via vs we what when where which while with without your our how why can do does not""".split())


def title_search(text: str, max_results: int = 20) -> list[dict]:
    """Title / keyword search. arXiv's index drops stop-words, so a `ti:for` term matches nothing and
    would zero an AND query: try the exact title phrase first, then AND over the content words
    (title, then title+abstract)."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    content = [w for w in words if len(w) > 1 and w.lower() not in STOPWORDS][:10]
    if not content:
        return []
    queries = []
    if len(words) >= 3:
        queries.append('ti:"' + " ".join(words) + '"')
    queries.append(" AND ".join(f"ti:{w}" for w in content))
    queries.append(" AND ".join(f"all:{w}" for w in content))
    out: dict[str, dict] = {}
    for q in queries:
        for p in search(q, max_results=max_results, sort_by="relevance", page_size=max_results):
            out.setdefault(p["id"], p)
        if len(out) >= max_results or (out and q.startswith('ti:"')):
            break
    return list(out.values())[:max_results]


def daterange(d0: date, d1: date):
    d = d0
    while d <= d1:
        yield d
        d += timedelta(days=1)
