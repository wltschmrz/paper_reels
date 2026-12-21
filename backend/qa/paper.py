"""Paper text for Q&A: page text, tables re-emitted one cell per line, retrieval units.

Plain PDF text flattens a table into one cell per line, and multi-level headers
("CIFAR-10" over "NFE 1 | NFE 2 | NFE 4") lose their span. Both models then read the
wrong cell, so every detected table is also written out as self-contained cell lines:
"Table 1 (p. 9) | p = 0.75 | FFHQ 64×64 · NFE 1 | 8.67 ± 0.30".
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Unit:
    """A retrieval unit: a passage of page text or one table cell line."""

    page: int
    text: str
    kind: str  # "text" | "table"


@dataclass
class Paper:
    pages: list[str]  # page text, running headers removed
    prose: list[str] = field(default_factory=list)  # page text outside detected tables
    tables: dict[int, list[str]] = field(default_factory=dict)  # page -> cell lines
    references_page: int | None = None  # first page of the reference list
    appendix_page: int | None = None  # first page after the reference list

    def text(self, pages=None, references=False):
        """Pages with [page N] markers, each followed by its table cell lines."""
        out = []
        for i, t in enumerate(self.pages, start=1):
            if pages is not None and i not in pages:
                continue
            if not references and self._is_reference_only(i):
                continue
            out.append(f"[page {i}]\n{t.strip()}")
            if self.tables.get(i):
                out.append("[table cells, page %d]\n%s" % (i, "\n".join(self.tables[i])))
        return "\n\n".join(out)

    def _is_reference_only(self, page):
        if self.references_page is None:
            return False
        end = self.appendix_page or len(self.pages) + 1
        return self.references_page < page < end

    def units(self, words=60, stride=30):
        """Overlapping text windows plus one unit per table cell line."""
        out = []
        for i, t in enumerate(self.pages, start=1):
            if self._is_reference_only(i):
                continue
            toks = re.sub(r"-\n(?=[a-z])", "", t).split()
            for s in range(0, max(len(toks) - stride, 1), stride):
                out.append(Unit(i, " ".join(toks[s : s + words]), "text"))
            out += [Unit(i, line, "table") for line in self.tables.get(i, [])]
        return out


def _running_headers(pages):
    """First lines that repeat on at least half of the pages (e.g. 'Preprint. Work in progress.')."""
    firsts = Counter()
    for t in pages:
        lines = [l.strip() for l in t.splitlines() if l.strip()]
        firsts.update(set(lines[:2]))
    return {l for l, n in firsts.items() if n >= max(3, len(pages) // 2) and not l.isdigit()}


def _clean_cell(c):
    if c is None:
        return ""
    return re.sub(r"\s+", " ", str(c).replace("\n", " ")).strip()


def table_cell_lines(header, rows, label):
    """One line per body cell: label | row key | column name | value.

    `header` cells may hold two levels joined by a newline ("CIFAR-10\\nNFE 2"). The
    upper level is given to the columns whose lower level repeats across the table,
    using the nearest column that names a group (pymupdf puts a spanning group label
    in the middle column only).
    """
    levels = [[p.strip() for p in str(h or "").split("\n") if p.strip()] for h in header]
    lower = [lv[-1] if lv else "" for lv in levels]
    group = [" ".join(lv[:-1]) if len(lv) > 1 else "" for lv in levels]
    repeats = {n for n, k in Counter(lower).items() if n and k > 1}
    labelled = [j for j, g in enumerate(group) if g and lower[j] in repeats]
    for j in range(len(header)):
        if not group[j] and lower[j] in repeats and labelled:
            group[j] = group[min(labelled, key=lambda k: (abs(k - j), k))]
    names = [
        (f"{group[j]} · {lower[j]}" if group[j] and lower[j] in repeats else " ".join(levels[j]))
        or f"column {j + 1}"
        for j in range(len(header))
    ]

    # Rows that pymupdf merged into one cell ("0.00\n0.25\n...") are split back apart.
    exploded = []
    for r in rows:
        parts = [str(c or "").split("\n") for c in r]
        n = {len(p) for p in parts if any(x.strip() for x in p)}
        if len(n) == 1 and (k_rows := n.pop()) > 1:
            exploded += [[p[k] if k < len(p) else "" for p in parts] for k in range(k_rows)]
        else:
            exploded.append([str(c or "") for c in r])

    out = []
    for r in exploded:
        cells = [_clean_cell(c) for c in r]
        if not any(cells[1:]):
            continue
        key = f"{lower[0]} = {cells[0]}" if lower[0] and re.fullmatch(r"[\w.+-]{1,12}", lower[0]) and cells[0] else cells[0]
        for j in range(1, len(cells)):
            if cells[j]:
                out.append(f"{label} | {key} | {names[j]} | {cells[j]}")
    return out


def _caption(page, bbox):
    """'Table N' label of the caption block nearest above (or below) the table."""
    best = None
    for b in page.get_text("blocks"):
        m = re.match(r"\s*(Table\s+[A-Z]?\d+)", b[4])
        if not m:
            continue
        dist = bbox[1] - b[3] if b[3] <= bbox[1] + 5 else b[1] - bbox[3] + 30
        if dist >= -5 and (best is None or dist < best[0]):
            best = (dist, m.group(1))
    return best[1] if best else "Table"


def load(pdf_path):
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    raw = [p.get_text() for p in doc]
    headers = _running_headers(raw)
    pages = ["\n".join(l for l in t.splitlines() if l.strip() not in headers) for t in raw]
    paper = Paper(pages)
    for i, page in enumerate(doc, start=1):
        lines = []
        found = page.find_tables().tables
        inside = lambda b: any(t.bbox[0] - 2 <= (b[0] + b[2]) / 2 <= t.bbox[2] + 2
                               and t.bbox[1] - 2 <= (b[1] + b[3]) / 2 <= t.bbox[3] + 2 for t in found)
        paper.prose.append("\n".join(b[4] for b in page.get_text("blocks")
                                     if not inside(b) and b[4].strip() not in headers))
        for t in found:
            data = t.extract()
            if t.row_count < 2 or t.col_count < 2 or not data:
                continue
            header = t.header.names if t.header and not t.header.external else data[0]
            body = data[1:] if not (t.header and t.header.external) else data
            filled = sum(bool(_clean_cell(c)) for r in body for c in r)
            if filled < 0.4 * max(1, sum(len(r) for r in body)):
                continue
            label = f"{_caption(page, t.bbox)} (p. {i})"
            lines += table_cell_lines([str(h or "") for h in header], body, label)
        if lines:
            paper.tables[i] = lines

    for i, t in enumerate(pages, start=1):
        if re.search(r"^(REFERENCES|References|Bibliography)\s*$", t, flags=re.M):
            paper.references_page = i
            break
    if paper.references_page:
        # The reference list ends at the first later page that opens an appendix or no
        # longer reads like citations; without this, an undetected appendix (tables,
        # proofs) would be dropped with the references.
        for i in range(paper.references_page + 1, len(pages) + 1):
            first = next((l.strip() for l in pages[i - 1].splitlines() if l.strip()), "")
            if re.match(r"^(A|APPENDIX|Appendix\b|A\.\d|A\s+[A-Z])", first) or not _citations(pages[i - 1]):
                paper.appendix_page = i
                break
    return paper


def _citations(text):
    """True if the page reads like a reference list (many lines carry a year or arXiv id)."""
    lines = [l for l in text.splitlines() if l.strip()]
    hits = sum(bool(re.search(r"\b(19|20)\d{2}[a-z]?\b|arXiv|Proceedings|Conference|Journal", l)) for l in lines)
    return hits >= 5 and hits >= 0.2 * len(lines)


def fit_text(paper, budget, count):
    """Full text if it fits `budget` tokens; otherwise drop pages from the end (appendix first)."""
    pages = list(range(1, len(paper.pages) + 1))
    sizes = {i: count(paper.text([i])) for i in pages}
    while sum(sizes[i] for i in pages) > budget and len(pages) > 1:
        pages.pop()
    while True:  # page-wise counts are approximate; confirm on the joined text
        text = paper.text(pages)
        if len(pages) < len(paper.pages):
            text += "\n\n[remaining pages omitted for length]"
        if count(text) <= budget or len(pages) == 1:
            return text, pages
        pages.pop()


_STOP = set(
    "a an the of in on for to and or is are was were be by with as at from that this "
    "what which how why does do did it its their there than then into about paper".split()
)


def _terms(s):
    s = s.lower().replace("×", "x").replace("−", "-")
    return [t for t in re.findall(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", s) if t not in _STOP]


def retrieve(units, question, k=12, max_words=700):
    """BM25 over passages and table cell lines; returns the best units within a word budget."""
    q = _terms(question)
    docs = [_terms(u.text) for u in units]
    n = len(docs)
    avg = sum(map(len, docs)) / max(n, 1)
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for u, d in zip(units, docs):
        tf = Counter(d)
        s = sum(
            math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d) / avg))
            for t in set(q) if t in tf
        )
        if s > 0:
            scored.append((s, u))
    scored.sort(key=lambda x: -x[0])
    out, words = [], 0
    for s, u in scored:
        w = len(u.text.split())
        if len(out) >= k or words + w > max_words:
            break
        out.append(u)
        words += w
    return out


def _lead_value(cell):
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", cell.replace("−", "-"))
    return float(m.group(1)) if m else None


def column_summaries(paper, picked, max_groups=2):
    """For table cells among `picked`, the whole column sorted by value, with its extremes.

    Models misread "lowest/highest" over a list of cells (both LLaDA2.1-mini and Qwen3-8B
    picked the wrong row of Table 1), so the comparison is done here instead.
    """
    groups = []
    for u in picked:
        if u.kind == "table":
            label, _, column, _ = u.text.split(" | ")
            if (label, column) not in groups:
                groups.append((label, column))
    out = []
    for label, column in groups[:max_groups]:
        cells = [l.split(" | ") for lines in paper.tables.values() for l in lines]
        rows = [(r[1], r[3], _lead_value(r[3])) for r in cells if r[0] == label and r[2] == column]
        numeric = [r for r in rows if re.fullmatch(r"-?\d+(?:\.\d+)?\s*(?:±\s*\d+(?:\.\d+)?)?\s*%?\s*[*∗†‡]*", r[1].replace("−", "-"))]
        if len(numeric) < 3 or len(numeric) < 0.8 * len(rows):
            continue  # not a column of measurements (e.g. a hyperparameter table)
        rows = numeric
        rows.sort(key=lambda r: r[2])
        page = int(re.search(r"p\. (\d+)", label).group(1)) if re.search(r"p\. (\d+)", label) else 0
        listing = "; ".join(f"{k}: {v}" for k, v, _ in rows)
        out.append(Unit(page, f"{label} | {column} | sorted from lowest to highest value: {listing} "
                              f"(lowest: {rows[0][0]}, {rows[0][1]}; highest: {rows[-1][0]}, {rows[-1][1]})", "table summary"))
    return out
