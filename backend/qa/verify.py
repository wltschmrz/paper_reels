"""Check an answer's numbers and pointers (Section 4.3, Theorem 2, Table 1, page 7)
against the paper text, and drop sentences that cite things the paper does not contain.

Invented numbers and references are caught directly. A real number taken from the wrong
table cell is caught only when the sentence (or question) names a different row value
("p = 1.0"), a different column group ("CIFAR-10" vs "FFHQ"), another row's name
("StyleGAN2") or a different table ("Table 1") than the cell it came from, or when a
"lowest/highest" question is answered with a value that is not that column's extreme.
"""

import re
from dataclasses import dataclass

_NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.]*\d)")
_REF = re.compile(
    r"\b(Section|Sec\.|§|Theorem|Thm\.|Lemma|Proposition|Prop\.|Corollary|Definition|"
    r"Assumption|Table|Figure|Fig\.|Equation|Eq\.|Eqs\.|Appendix|page|p\.)\s*"
    r"\(?([A-Z]?\d+(?:\.\d+)*|[IVX]+\b|[A-Z](?:\.\d+)*)\)?",
)
_KIND = {
    "sec.": "section", "§": "section", "thm.": "theorem", "prop.": "proposition",
    "fig.": "figure", "eq.": "equation", "eqs.": "equation", "p.": "page",
}


@dataclass
class Claim:
    kind: str  # "number" or a reference kind ("section", "theorem", ...)
    text: str
    found: bool


def _norm(s):
    return (s.replace("−", "-").replace("–", "-").replace("×", "x").replace(" ", " ")
            .replace("ﬁ", "fi").replace("ﬂ", "fl"))


def _values(text):
    out = set()
    for m in _NUM.finditer(text):
        try:
            out.add(round(float(m.group()), 6))
        except ValueError:
            pass
    return out


class Checker:
    def __init__(self, paper_text, n_pages, cells=()):
        """`paper_text` should not include the table cell lines; pass them as `cells`."""
        self.text = _norm(paper_text)
        self.values = _values(self.text)
        self.n_pages = n_pages
        heading = r"^((?:[1-9]|1\d)(?:\.\d+){0,2})\.?"
        self.sections = set(re.findall(heading + r"\s*\n(?=[A-Z][A-Za-z])", self.text, flags=re.M))
        self.sections |= set(re.findall(heading + r"\s+[A-Z][A-Za-z]", self.text, flags=re.M))
        self.sections |= set(re.findall(r"^([IVX]+)\.\s+[A-Z]", self.text, flags=re.M))
        self.cells = [c.split(" | ") for c in map(_norm, cells) if c.count(" | ") == 3]
        self.cell_values = set().union(*(_values(c[3]) for c in self.cells)) if self.cells else set()
        self.key_values = set()
        for label, key, column, _ in self.cells:  # row keys and column names are not results
            self.key_values |= _values(f"{key} {column}")
            self.text += "\n" + label.split(" (")[0]
        self.values |= self.key_values
        self.groups = {}
        for label, _, column, _ in self.cells:
            if " · " in column:
                self.groups.setdefault(label, set()).add(column.split(" · ")[0])
        self.appendix = set(re.findall(r"^([A-Z](?:\.\d+)*)\s*$", self.text, flags=re.M))
        self.appendix |= set(re.findall(r"Appendix\s+([A-Z](?:\.\d+)*)", self.text))

    def _ref_found(self, kind, label):
        if kind == "page":
            return label.isdigit() and 1 <= int(label) <= self.n_pages
        if kind == "section":
            return label in self.sections or bool(re.search(rf"(Section|Sec\.|§)\s*{re.escape(label)}\b", self.text))
        if kind == "appendix":
            return label in self.appendix
        if kind == "equation":
            return bool(re.search(rf"\({re.escape(label)}\)", self.text))
        word = {"theorem": "Theorem", "lemma": "Lemma", "proposition": "Proposition",
                "corollary": "Corollary", "definition": "Definition", "assumption": "Assumption",
                "table": "Table", "figure": r"(?:Figure|Fig\.)"}[kind]
        return bool(re.search(rf"{word}\s*{re.escape(label)}\b", self.text))

    def claims(self, answer, question=""):
        answer = _norm(answer)
        out, spans = [], []
        for m in _REF.finditer(answer):
            kind = m.group(1).lower()
            kind = _KIND.get(kind, kind)
            out.append(Claim(kind, m.group(0).strip(), self._ref_found(kind, m.group(2))))
            spans.append(m.span())
        question = _norm(question)
        allowed = _values(question)
        for sent in re.split(r"(?<=[.!?])\s+|\n+", answer):
            for m in _NUM.finditer(sent):
                if any(answer.find(sent) + m.start() in range(a, b) for a, b in spans):
                    continue
                s = m.group()
                if "." not in s and len(s.lstrip("-")) < 2:
                    continue  # single digits are too common to check
                v = round(float(s), 6)
                precise = "." in s and len(s.split(".")[1]) >= 2  # e.g. an FID like 6.36
                if v in allowed or v in self.key_values:
                    out.append(Claim("number", s, True))
                elif v in self.cell_values and (precise or v not in self.values):
                    # a table measurement, even if a caption repeats it: check the cell it came from
                    out.append(Claim("table value", s, self._cell_consistent(v, sent, question)))
                else:
                    out.append(Claim("number", s, v in self.values))
        return out

    def _cell_consistent(self, v, sentence, question):
        """True if some cell holding `v` agrees with the row value and column group named."""
        context = f"{sentence} {question}".lower()
        tables = set(re.findall(r"table\s+([a-z]?\d+)", context))
        for label, key, column, value in self.cells:
            if v not in _values(value):
                continue
            m = re.match(r"table\s+([a-z]?\d+)", label.lower())
            ok = not (tables and m and m.group(1) not in tables)
            m = re.fullmatch(r"(\w+) = (-?\d+(?:\.\d+)?)", key)
            if ok and m:
                named = [float(x) for x in re.findall(rf"\b{re.escape(m.group(1))}\s*=\s*(-?\d+(?:\.\d+)?)", sentence)]
                ok = not named or float(m.group(2)) in named
            group = column.split(" · ")[0] if " · " in column else None
            if ok and group:
                first = lambda g: g.split()[0].lower()
                others = {first(g) for g in self.groups.get(label, ()) if g != group}
                if first(group) not in context and any(o in context for o in others):
                    ok = False
            if ok and not m and self._other_row_named(label, key, column, context):
                ok = False
            if ok and not self._extreme_ok(label, column, value, sentence, question):
                ok = False
            if ok:
                return True
        return False

    def _extreme_ok(self, label, column, value, sentence, question):
        """For "lowest/highest" questions, a value given as the answer must be that extreme
        of its column (all four setups picked a wrong row of Table 1 at least once)."""
        want = re.search(r"\b(lowest|smallest|minimum|highest|largest|maximum)\b", question.lower())
        if not want or not re.search(r"\b(lowest|smallest|minimum|highest|largest|maximum|best|worst)\b", sentence.lower()):
            return True  # not a superlative question, or a sentence that only compares
        lead = lambda x: (lambda m: float(m.group()) if m else None)(re.match(r"\s*-?\d+(?:\.\d+)?", x))
        col = [lead(c[3]) for c in self.cells if c[0] == label and c[2] == column]
        col = [x for x in col if x is not None]
        mine = lead(value)
        if mine is None or len(col) < 2:
            return True
        target = min(col) if want.group(1) in ("lowest", "smallest", "minimum") else max(col)
        return mine == target

    def _other_row_named(self, label, key, column, context):
        """True if the sentence/question names another row of this column more fully than
        this cell's row ("StyleGAN2" vs the row "StyleGAN [28]"; "Ours, L_simple, large"
        vs "Ours (L) simple")."""
        def toks(k):
            k = re.sub(r"\[\d+(?:,\s*\d+)*\]", " ", k.split(" = ", 1)[-1])
            return {t for t in re.findall(r"[a-z0-9]+", k.lower()) if not t.isdigit() or len(t) > 1}
        said = set(re.findall(r"[a-z0-9]+", context))
        own = toks(key)
        mine = len(own & said)
        for l2, k2, c2, _ in self.cells:
            if l2 == label and c2 == column and k2 != key:
                other = toks(k2)
                hit = len(other & said)
                if other and hit == len(other) and hit > mine:
                    return True
        return False


def scrub(answer, claims):
    """Remove sentences that contain an unverified claim; say how many were removed."""
    bad = [c.text for c in claims if not c.found]
    if not bad:
        return answer
    pieces = re.split(r"(?<=[.!?])\s+|\n+", answer)
    kept = [p for p in pieces if not any(b in _norm(p) for b in bad)]
    removed = len([p for p in pieces if p.strip()]) - len([p for p in kept if p.strip()])
    text = " ".join(p.strip() for p in kept if p.strip())
    if not text:
        return "I could not find a reliable answer to this in the paper."
    return f"{text}\n\n(Removed {removed} statement{'s' if removed != 1 else ''} citing numbers or sections not found in the paper.)"
