"""Answer a reader's question about one paper.

Pipeline ("grounded", the default):
1. the whole paper (or as many pages as fit) goes first, so its keys/values are shared
   by every question about it; table cells are written out one per line;
2. the passages and table cells that best match the question are repeated right before
   the question, and each table column they touch is listed sorted by value with its
   lowest and highest row (models misjudge "lowest" over a list of cells);
3. numbers and section/theorem/table/page pointers in the answer are checked against the
   paper; if any is not found, the model answers once more with that feedback, and
   sentences that still cite unverifiable items are removed.

"verified" (default) keeps the plain paper text and adds excerpts only when the question
touches a table column (then the matching passages/cells and the sorted column), plus
step 3. On the 27-question evaluation the table lines and excerpts of "grounded" did not
help non-table questions and made LLaDA stutter more (docs/DLLM_QA.md). "plain" turns
1's table lines, 2 and 3 off.
"""

import time
from pathlib import Path

from . import paper as P
from . import verify as V

SYSTEM = (
    "You are ScholarShorts AI. You answer readers' questions about one research paper, "
    "whose full text is given to you. Answer only from the paper. Point to the section, "
    "theorem, equation, table or page that supports the answer. If the paper does not "
    "contain the answer, say so plainly instead of guessing. Answer in English, in at most "
    "150 words."
)
GROUNDING = (
    " Table cells are also listed one per line as 'Table N (p. P) | row | column | value'. "
    "When you give a number, copy it exactly from the paper or from one of those lines; "
    "never estimate or invent numbers or section numbers."
)


READER_CHARS = 4000  # reel transcript + moment + history, kept inside the prompt's reserve


def reader_parts(context, history):
    """The optional reader context: what the reader is watching and the earlier turns."""
    out = {}
    reel = (context or {}).get("reel") or {}
    if reel.get("transcript"):
        out["reel"] = (f"Title: {reel.get('title') or ''}\nNarration: " + reel["transcript"])[:2400]
    m = reel.get("moment") or {}
    if m.get("label"):
        out["moment"] = f"The reader paused the video at {m['label']}" + (
            f", where the narration says: \"{m['narration'][:600]}\"" if m.get("narration") else "") + "."
    turns = [t for t in (history or []) if t.get("answer")][-3:]
    if turns:
        out["history"] = "\n".join(f"Q: {t['question'][:300]}\nA: {t['answer'][:500]}" for t in turns)
    return out


def reader_context(context, history):
    parts = reader_parts(context, history)
    if not parts:
        return ""
    s = ""
    if "reel" in parts:
        s += ("The reader is watching a short video about this paper. Its narration simplifies the paper; "
              "the paper is authoritative.\n<video>\n" + parts["reel"] + "\n</video>\n")
    if "moment" in parts:
        s += parts["moment"] + "\n"
    if "history" in parts:
        s += "Earlier questions from this reader and your answers:\n" + parts["history"] + "\n"
    return s[:READER_CHARS] + "\n"


class QAEngine:
    def __init__(self, model, papers_dir, pipeline="verified", reserve_tokens=2000, column_summaries=True):
        assert pipeline in ("plain", "grounded", "verified")
        self.model = model
        self.papers_dir = Path(papers_dir)
        self.pipeline = pipeline
        self.grounded = pipeline == "grounded"  # table lines in the text + retrieved excerpts
        self.checks = pipeline != "plain"  # verification, retry and scrub
        self.system = SYSTEM + (GROUNDING if self.grounded else "")
        self.reserve = reserve_tokens  # question, excerpts and chat markup
        self.column_summaries = column_summaries
        self._papers = {}

    def _load(self, paper_id):
        if paper_id not in self._papers:
            pdf = self.papers_dir / f"{paper_id}.pdf"
            if not pdf.exists():
                raise FileNotFoundError(f"{pdf} is missing; run `npm run papers:sync` first")
            try:
                doc = P.load(pdf)
            except Exception as e:  # corrupt or encrypted PDF
                raise ValueError(f"{type(e).__name__}: {e}") from e
            if not "".join(doc.pages).strip():
                raise ValueError("the PDF has no extractable text (scanned?)")
            cells = [line for lines in doc.tables.values() for line in lines]
            checker = V.Checker("\n".join(doc.prose), len(doc.pages), cells)
            units = doc.units()
            if not self.grounded:
                doc.tables = {}
            count = lambda s: len(self.model.tok(s)["input_ids"])
            budget = self.model.max_context - self.model.gen_length - self.reserve
            text, pages = P.fit_text(doc, budget, count)
            self._papers = {paper_id: (doc, text, pages, checker, units)}  # one paper resident
        return self._papers[paper_id]

    def _user(self, text, question, excerpts, feedback="", reader=""):
        parts = ["<paper>\n" + text + "\n</paper>\n"]
        if reader:  # after the paper, so the cached paper prefix stays the same
            parts.append(reader)
        if excerpts:
            parts.append("Passages and table cells from the paper that may be relevant:\n"
                         + "\n".join(f"- [p. {u.page}] {u.text}" for u in excerpts) + "\n")
        parts.append("Answer the reader's question about the paper above.")
        if feedback:
            parts.append(feedback)
        parts.append("Question: " + question)
        return "\n".join(parts)

    def _prefix_len(self, text):
        """Tokens shared by every prompt for this paper (everything up to the paper's end)."""
        variants = [
            self.model.chat_ids(self.system, self._user(text, "a", [])),
            self.model.chat_ids(self.system, self._user(text, "a", [P.Unit(1, "b", "text")])),
            self.model.chat_ids(self.system, self._user(text, "a", [], feedback="Note: c")),
        ]
        n = 0
        while n < min(map(len, variants)) and len({v[n] for v in variants}) == 1:
            n += 1
        return n

    def answer(self, paper_id, question, context=None, history=None):
        t0 = time.time()
        reader = reader_context(context, history)
        doc, text, pages, checker, units = self._load(paper_id)
        excerpts = P.retrieve(units, question) if self.grounded else []
        if self.checks and self.column_summaries:
            hits = excerpts or P.retrieve(units, question)
            summaries = P.column_summaries(doc, hits)
            if summaries and not self.grounded:
                excerpts = hits  # a table question: show the matching passages and cells too
            excerpts = excerpts + summaries
        prefix_len = self._prefix_len(text)
        attempts = []
        feedback = ""
        for attempt in range(2 if self.checks else 1):
            ids = self.model.chat_ids(self.system, self._user(text, question, excerpts, feedback, reader))
            prefill_s = self.model.use_prefix(paper_id, ids, prefix_len)
            raw, stats = self.model.generate(ids)
            claims = checker.claims(raw, question)  # reported for both pipelines
            attempts.append({"answer": raw, "stats": {**stats, "paper_prefill_s": prefill_s},
                             "unverified": [c.text for c in claims if not c.found]})
            bad = attempts[-1]["unverified"]
            if not bad or not self.checks:
                break
            feedback = ("Note: an earlier answer cited " + ", ".join(dict.fromkeys(bad))
                        + ", which do not appear in the paper (or not where it said). "
                        "Do not repeat them; use only values and section numbers that appear in the paper.")
        final = attempts[-1]
        answer = V.scrub(final["answer"], checker.claims(final["answer"], question)) if self.checks else final["answer"]
        return {
            "paper_id": paper_id,
            "question": question,
            "answer": answer,
            "model": self.model.name,
            "model_family": self.model.family,
            "pipeline": self.pipeline,
            "pages_in_context": f"{len(pages)}/{len(doc.pages)}",
            "reader_context": sorted(k for k in ("reel", "moment", "history") if k in reader_parts(context, history)),
            "attempts": attempts,
            "seconds": round(time.time() - t0, 1),
        }
