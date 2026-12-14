import httpx
import pytest
from fastapi.testclient import TestClient

from app import api as api_module, db, service, settings
from qa import paper as P, verify as V
from qa import server as qa_server

CELLS = [
    "Table 1 (p. 9) | p = 0.75 | FFHQ 64×64 · NFE 1 | 8.67 ± 0.30",
    "Table 1 (p. 9) | p = 0.50 | CIFAR-10 · NFE 1 | 5.51 ± 0.06",
    "Table 1 (p. 9) | p = 0.75 | CIFAR-10 · NFE 1 | 5.46 ± 0.06",
    "Table 2 (p. 25) | p = 1.00 | NFE 1 | 39.58 ± 5.96",
]
PROSE = "1\nIntroduction\nFlow maps.\n3.3\nNormalization\nTheorem 4 shows that p = 1.0 bounds updates (20).\n"
QUESTION = "According to Table 1, which p gives the lowest one-step FID on FFHQ 64x64?"


def test_table_cells_keep_spanning_groups_and_split_merged_rows():
    header = ["p", "Bounded\nupdates", "NFE 1", "CIFAR-10\nNFE 2", "NFE 4", "NFE 1", "FFHQ 64×64\nNFE 2", "NFE 4"]
    rows = [["0.75", "✓", "5.46 ± 0.06", "5.05", "4.78", "8.67 ± 0.30", "6.86", "7.69"]]
    lines = P.table_cell_lines(header, rows, "Table 1 (p. 9)")
    assert "Table 1 (p. 9) | p = 0.75 | FFHQ 64×64 · NFE 1 | 8.67 ± 0.30" in lines
    assert "Table 1 (p. 9) | p = 0.75 | CIFAR-10 · NFE 1 | 5.46 ± 0.06" in lines
    assert "Table 1 (p. 9) | p = 0.75 | Bounded updates | ✓" in lines
    merged = P.table_cell_lines(["p", "NFE 1"], [["0.00\n0.25", "74.01\n56.61"]], "Table 2 (p. 25)")
    assert merged == ["Table 2 (p. 25) | p = 0.00 | NFE 1 | 74.01", "Table 2 (p. 25) | p = 0.25 | NFE 1 | 56.61"]


def test_retrieve_prefers_matching_table_cells():
    units = [P.Unit(9, c, "table") for c in CELLS] + [P.Unit(1, "Flow maps learn the ODE solution map.", "text")]
    top = P.retrieve(units, QUESTION, k=1)
    assert top[0].text.startswith("Table 1") and "FFHQ" in top[0].text


@pytest.fixture
def checker():
    return V.Checker(PROSE, n_pages=25, cells=CELLS)


def test_verifier_accepts_values_quoted_from_the_right_cell(checker):
    answer = "In Table 1, p = 0.75 gives FID 8.67 ± 0.30 on FFHQ (Section 3.3, Theorem 4, page 9)."
    assert all(c.found for c in checker.claims(answer, QUESTION))


@pytest.mark.parametrize(
    "answer",
    [
        "The FID is 9.99 on FFHQ.",  # invented value
        "p = 1.0 gives 5.51 on FFHQ 64×64.",  # real value from another row and column
        "Table 1 reports 39.58 for p = 1.0.",  # value from another table
        "This is shown in Section 4.3.",  # no such section
    ],
)
def test_verifier_flags(checker, answer):
    assert not all(c.found for c in checker.claims(answer, QUESTION))


def test_scrub_removes_only_unverified_sentences(checker):
    answer = "Normalization bounds updates (Theorem 4). The FID drops to 9.99."
    out = V.scrub(answer, checker.claims(answer, QUESTION))
    assert out.startswith("Normalization bounds updates (Theorem 4).")
    assert "9.99" not in out and "Removed 1 statement" in out


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(service, "DATA", tmp_path)
    monkeypatch.setattr(api_module, "API_TOKEN", "unit-test-token")
    return TestClient(api_module.app, headers={"x-ss-token": "unit-test-token"})


def test_questions_need_owner_library_paper_text_and_service(client, monkeypatch):
    monkeypatch.setattr(settings, "QA_URL", "")
    url = "/api/papers/2610.20674/questions"
    assert client.post(url, json={"question": "Why?"}, headers={"x-ss-token": ""}).status_code == 401
    assert client.post("/api/papers/9999.99999/questions", json={"question": "Why?"}).status_code == 404
    assert client.post(url, json={"question": "   "}).status_code == 422
    assert client.post(url, json={"question": "Why?"}).status_code == 503


def test_questions_are_forwarded_and_internals_dropped(client, monkeypatch):
    monkeypatch.setattr(settings, "QA_URL", "http://qa.local")
    seen = {}

    def fake_post(url, json, timeout):
        seen.update(url=url, body=json)
        return httpx.Response(200, json={
            "paper_id": "2610.20674", "question": "Why?", "answer": "Because of Theorem 4.",
            "model": "LLaDA2.1-mini", "model_family": "discrete diffusion", "pipeline": "grounded",
            "seconds": 12.0, "attempts": [{"answer": "draft"}],
        })

    monkeypatch.setattr(httpx, "post", fake_post)
    r = client.post("/api/papers/2610.20674/questions", json={"question": " Why? "})
    assert r.status_code == 200
    assert r.json()["answer"] == "Because of Theorem 4." and "attempts" not in r.json()
    assert seen == {"url": "http://qa.local/answer", "body": {"paper_id": "2610.20674", "question": "Why?"}}


class FakeEngine:
    model = type("M", (), {"name": "fake", "family": "test"})()
    pipeline = "verified"

    def __init__(self):
        self.calls = []

    def answer(self, paper_id, question, context=None, history=None):
        self.calls.append({"paper_id": paper_id, "context": context, "history": history})
        return {"paper_id": paper_id, "answer": f"ok: {question}"}


@pytest.fixture
def qa_service(monkeypatch, tmp_path):
    (tmp_path / "2610.20674.pdf").write_bytes(b"%PDF-1.5 cached")
    monkeypatch.setenv("SS_QA_PAPERS", str(tmp_path))
    monkeypatch.delenv("SS_QA_TOKEN", raising=False)
    engine = FakeEngine()
    monkeypatch.setitem(qa_server.state, "engine", engine)
    return TestClient(qa_server.app), engine, tmp_path  # no lifespan: the fake engine stands in for the model


def test_qa_service_answers_cached_papers_and_rejects_papers_without_pdf(qa_service):
    c, engine, _ = qa_service
    health = c.get("/health").json()
    assert {k: health[k] for k in ("ready", "model", "family", "pipeline")} == {
        "ready": True, "model": "fake", "family": "test", "pipeline": "verified"}
    assert "cuda" in health["gpu"]
    r = c.post("/answer", json={"paper_id": "9999.99999", "question": "q"})
    assert r.status_code == 404 and "no PDF cached" in r.json()["detail"]
    ctx = {"reel": {"title": "T", "transcript": "narration", "moment": {"t": 3, "label": "0:03"}}}
    r = c.post("/answer", json={"paper_id": "2610.20674", "question": " q ", "context": ctx,
                                "history": [{"question": "a", "answer": "b"}]})
    assert r.json()["answer"] == "ok: q"
    assert engine.calls[-1] == {"paper_id": "2610.20674", "context": ctx, "history": [{"question": "a", "answer": "b"}]}


class FakeStream:
    def __init__(self, status, chunks, url):
        self.status_code, self.chunks, self.url = status, chunks, url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_bytes(self):
        yield from self.chunks


def test_qa_service_downloads_pdfs_of_any_paper_from_allowed_hosts(qa_service, monkeypatch):
    c, _, papers = qa_service
    seen = []

    def stream(method, url, **kw):
        seen.append(url)
        if "broken" in url:
            raise httpx.ConnectError("down")
        if "slow" in url:
            raise httpx.ReadTimeout("slow")
        body = [b"<html>"] if "html" in url else [b"%PDF-1.7 ", b"body"]
        return FakeStream(503 if "busy" in url else 200, body, url)

    monkeypatch.setattr(httpx, "stream", stream)
    r = c.post("/answer", json={"paper_id": "2501.00001", "question": "q", "pdf_url": "https://arxiv.org/pdf/2501.00001"})
    assert r.status_code == 200 and (papers / "2501.00001.pdf").read_bytes() == b"%PDF-1.7 body"
    c.post("/answer", json={"paper_id": "2501.00001", "question": "again", "pdf_url": "https://arxiv.org/pdf/2501.00001"})
    assert seen == ["https://arxiv.org/pdf/2501.00001"]  # downloaded once, then cached
    cases = {
        "https://evil.example/x.pdf": 422,  # host not allowed
        "http://arxiv.org/pdf/1": 422,  # not https
        "https://arxiv.org/html/2": 422,  # not a PDF
        "https://arxiv.org/broken": 502,
        "https://arxiv.org/slow": 502,
        "https://arxiv.org/busy": 502,
    }
    for i, (url, code) in enumerate(cases.items()):
        r = c.post("/answer", json={"paper_id": f"p{i}", "question": "q", "pdf_url": url})
        assert r.status_code == code, (url, r.json())
        assert not (papers / f"p{i}.pdf").exists()
    assert not list(papers.glob("*.part"))
    assert c.post("/answer", json={"paper_id": "../etc", "question": "q"}).status_code == 422


def test_qa_service_token_and_unloaded_model(qa_service, monkeypatch):
    c, _, _ = qa_service
    monkeypatch.setenv("SS_QA_TOKEN", "secret")
    assert c.post("/answer", json={"paper_id": "2610.20674", "question": "q"}).status_code == 401
    ok = c.post("/answer", json={"paper_id": "2610.20674", "question": "q"}, headers={"X-QA-Token": "secret"})
    assert ok.status_code == 200
    monkeypatch.delitem(qa_server.state, "engine")
    r = c.post("/answer", json={"paper_id": "2610.20674", "question": "q"}, headers={"X-QA-Token": "secret"})
    assert r.status_code == 503


def test_reader_context_goes_after_the_paper_and_is_bounded():
    from qa import engine as E

    ctx = {"reel": {"title": "Flow maps", "transcript": "x " * 5000, "moment": {"label": "0:12", "narration": "the loss"}}}
    hist = [{"question": f"q{i}", "answer": f"a{i}"} for i in range(5)] + [{"question": "pending", "answer": None}]
    s = E.reader_context(ctx, hist)
    assert len(s) <= E.READER_CHARS + 1 and "0:12" in s and "the loss" in s
    assert "q4" in s and "q1" not in s and "pending" not in s  # last three answered turns only
    assert E.reader_context(None, []) == ""
    eng = E.QAEngine.__new__(E.QAEngine)
    user = eng._user("PAPER", "Q?", [], reader="READER")
    assert user.index("</paper>") < user.index("READER") < user.index("Question: Q?")


def test_column_summary_lists_the_whole_column_sorted_with_extremes():
    paper = P.Paper(pages=["x"] * 9, tables={9: [
        "Table 1 (p. 9) | p = 0.50 | FFHQ 64×64 · NFE 1 | 8.93 ± 0.21",
        "Table 1 (p. 9) | p = 0.75 | FFHQ 64×64 · NFE 1 | 8.67 ± 0.30",
        "Table 1 (p. 9) | p = 1.00 | FFHQ 64×64 · NFE 1 | 10.11 ± 0.21",
        "Table 1 (p. 9) | p = 0.75 | CIFAR-10 · NFE 1 | 5.46 ± 0.06",
    ]})
    picked = [P.Unit(9, paper.tables[9][2], "table")]
    (s,) = P.column_summaries(paper, picked)
    assert "p = 0.75: 8.67 ± 0.30; p = 0.50: 8.93 ± 0.21; p = 1.00: 10.11 ± 0.21" in s.text
    assert "lowest: p = 0.75, 8.67 ± 0.30" in s.text and "CIFAR" not in s.text


def test_verifier_flags_a_value_from_a_differently_named_row():
    cells = [
        "Table 4 (p. 13) | Model = StyleGAN [28] | LSUN Cat | 8.53∗",
        "Table 4 (p. 13) | Model = StyleGAN2 [30] | LSUN Cat | 6.93",
        "Table 4 (p. 13) | Model = Ours (L ) simple | LSUN Bedroom | 6.36",
        "Table 4 (p. 13) | Model = Ours (L , large) simple | LSUN Bedroom | 4.90",
    ]
    c = V.Checker("Table 4 compares FID on LSUN.", 25, cells)
    q_cat = "In Table 4, which model has the lowest FID on LSUN Cat?"
    assert not all(x.found for x in c.claims("StyleGAN2 has the lowest FID, 8.53.", q_cat))
    assert all(x.found for x in c.claims("StyleGAN2 has the lowest FID, 6.93.", q_cat))
    q_bed = "In Table 4, what FID does Ours (L_simple, large) obtain on LSUN Bedroom?"
    assert not all(x.found for x in c.claims("It obtains 6.36.", q_bed))
    assert all(x.found for x in c.claims("It obtains 4.90.", q_bed))


def test_verifier_flags_a_wrong_extreme_for_lowest_questions(checker):
    q = "According to Table 1, which p gives the lowest NFE 1 FID on CIFAR-10?"
    cells = CELLS + ["Table 1 (p. 9) | p = 1.00 | CIFAR-10 · NFE 1 | 5.61 ± 0.20"]
    c = V.Checker(PROSE, 25, cells)
    assert all(x.found for x in c.claims("The lowest is p = 0.75 with 5.46 ± 0.06.", q))
    assert not all(x.found for x in c.claims("The lowest is p = 1.0 with 5.61 ± 0.20.", q))
    # a comparison sentence may cite a non-extreme value
    assert all(x.found for x in c.claims("It is lower than p = 1.0, which gives 5.61.", q))


class CharModel:
    """Stands in for LLaDA: one token per character, records prefill/generation calls."""

    name, family, max_context, gen_length = "char", "test", 20000, 50

    def __init__(self):
        self.prefills, self.prompts = [], []
        self.key = None

    def tok(self, s):
        return {"input_ids": list(s)}

    def chat_ids(self, system, user):
        return list(f"<s>{system}</s><u>{user}</u>")

    def use_prefix(self, key, ids, n):
        if self.key != (key, n):
            self.key = (key, n)
            self.prefills.append(key)
        return 0.0

    def generate(self, ids):
        self.prompts.append("".join(ids))
        return "The paper says the loss is bounded (Section 2).", {"answer_tokens": 9}


def test_engine_answers_from_a_real_pdf_and_reuses_the_paper_prefix(tmp_path):
    import pymupdf
    from qa.engine import QAEngine

    doc = pymupdf.open()
    for text in ["1 Introduction\nWe study bounded losses.", "2 Method\nThe loss is bounded by one."]:
        doc.new_page().insert_text((72, 72), text)
    doc.save(tmp_path / "2501.00001.pdf")
    model = CharModel()
    eng = QAEngine(model, tmp_path)
    ctx = {"reel": {"title": "Bounded", "transcript": "We explain the bound.", "moment": {"label": "0:05"}}}
    a = eng.answer("2501.00001", "Is the loss bounded?", context=ctx, history=[{"question": "Hi", "answer": "Hello"}])
    b = eng.answer("2501.00001", "Why?")
    assert a["answer"].startswith("The paper says") and a["reader_context"] == ["history", "moment", "reel"]
    assert b["reader_context"] == []
    assert model.prefills == ["2501.00001"]  # the paper prefix is computed once for both questions
    assert "We explain the bound." in model.prompts[0] and "0:05" in model.prompts[0]
    assert "The loss is bounded by one." in model.prompts[0]
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4 not really")
    with pytest.raises(ValueError):
        eng.answer("bad", "q")
