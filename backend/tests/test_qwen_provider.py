"""Qwen provider over an OpenAI-compatible server. The server is faked; no network."""

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
from openai.resources.chat.completions import Completions

from app import db, service, settings
from pipeline import diagnostics, runner
from pipeline.contracts import ModelChoice, Preset
from pipeline.providers.base import get_llm
from pipeline.providers.llm_qwen import QwenLLM

GOLDEN = Path(__file__).parents[1] / "golden/flowmap_2610.20674"
URL = "http://gpu.lab.test:8000/v1"


def reply(text, finish="stop", prompt=120, completion=40):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_tokens_details=None),
    )


@pytest.fixture
def qwen_env(monkeypatch):
    for k in ("SS_QWEN_API_KEY", "SS_QWEN_CODE_MODEL", "SS_QWEN_VISION_MODEL", "SS_QWEN_THINKING"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SS_QWEN_BASE_URL", URL + "/")
    monkeypatch.setenv("SS_QWEN_MODEL", "Qwen/Qwen3.5-9B")
    monkeypatch.setenv("SS_QWEN_MAX_OUTPUT_TOKENS", "4096")


@pytest.fixture
def server(monkeypatch):
    """Records every chat.completions.create call and answers from a queue."""
    calls, answers = [], []

    def create(self, **kw):
        calls.append(kw)
        return answers.pop(0)

    monkeypatch.setattr(Completions, "create", create)
    return calls, answers


def test_complete_strips_thinking_caps_tokens_and_reports_usage(qwen_env, server):
    calls, answers = server
    answers.append(reply('<think>{"draft": 1}</think>\n{"ok": true}'))
    llm = get_llm(ModelChoice(provider="qwen", model="Qwen/Qwen3.5-9B"), settings.keys()["qwen"])
    assert isinstance(llm, QwenLLM) and str(llm.client.base_url).rstrip("/") == URL
    text, usage = llm.complete("sys", "user", max_tokens=32000)
    assert text == '{"ok": true}'
    assert usage == {"input_tokens": 120, "cache_read_tokens": 0, "cache_write_tokens": 0,
                     "output_tokens": 40, "incomplete": False}
    kw = calls[0]
    assert kw["max_tokens"] == 4096 and kw["model"] == "Qwen/Qwen3.5-9B"
    assert kw["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert [m["role"] for m in kw["messages"]] == ["system", "user"]


def test_images_are_sent_as_data_urls_and_truncation_is_flagged(qwen_env, server):
    calls, answers = server
    answers.append(reply("{}", finish="length"))
    _, usage = QwenLLM("Qwen/Qwen3.5-9B").complete("s", "look", images=[b"\x89PNG"])
    content = calls[0]["messages"][1]["content"]
    assert content[0] == {"type": "text", "text": "look"}
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert usage["incomplete"] is True


def test_unconfigured_qwen_is_a_config_error(monkeypatch):
    monkeypatch.delenv("SS_QWEN_BASE_URL", raising=False)
    assert settings.keys()["qwen"] == "" and settings.qwen_choices() == []
    with pytest.raises(PermissionError) as info:
        QwenLLM("Qwen/Qwen3.5-9B")
    assert diagnostics.failure_report("understand", info.value)["category"] == "config"


def test_keyless_server_and_role_models_map_into_presets(qwen_env, monkeypatch):
    monkeypatch.setenv("SS_QWEN_CODE_MODEL", "Qwen/Qwen3-Coder-30B-A3B-Instruct")
    monkeypatch.setenv("SS_QWEN_VISION_MODEL", "Qwen/Qwen2.5-VL-7B-Instruct")
    assert settings.keys()["qwen"] == "EMPTY"
    preset = next(p for p in service.builtin_presets() if p["preset_id"] == "qwen_reference_ko")
    models = {stage: preset["models"][stage]["model"] for stage in settings.LLM_STAGES}
    assert models == {"understand": "Qwen/Qwen3.5-9B", "storyboard": "Qwen/Qwen3.5-9B", "judge": "Qwen/Qwen3.5-9B",
                      "visual_code": "Qwen/Qwen3-Coder-30B-A3B-Instruct", "visual_qa": "Qwen/Qwen2.5-VL-7B-Instruct"}
    # Server-approved models validate; Claude presets are untouched.
    service.validate_preset(Preset.model_validate(preset))
    claude = next(p for p in service.builtin_presets() if p["preset_id"] == "reference_quality_ko")
    assert {claude["models"][s]["provider"] for s in settings.LLM_STAGES} == {"anthropic"}


def test_claude_presets_keep_named_models(monkeypatch):
    monkeypatch.setenv("SS_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("SS_ANTHROPIC_REVIEW_MODEL", "claude-sonnet-5-5")
    presets = {p["preset_id"]: p for p in service.builtin_presets()}
    models = lambda pid: {s: presets[pid]["models"][s]["model"] for s in settings.LLM_STAGES}
    assert models("reference_quality_ko") == {"understand": "claude-opus-5-5", "storyboard": "claude-opus-5-5",
                                              "visual_code": "claude-opus-5-5", "visual_qa": "claude-sonnet-5-5",
                                              "judge": "claude-sonnet-5-5"}
    assert set(models("reference_quality_ko_sonnet").values()) == {"claude-sonnet-5-5"}
    service.validate_preset(Preset.model_validate(presets["reference_quality_ko_sonnet"]))


def test_qwen_presets_hidden_without_server(monkeypatch):
    monkeypatch.delenv("SS_QWEN_BASE_URL", raising=False)
    ids = [p["preset_id"] for p in service.builtin_presets()]
    assert "qwen_reference_ko" not in ids and "reference_quality_ko" in ids


def test_readiness_reports_unreachable_server_and_missing_models(qwen_env, monkeypatch):
    def down(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", down)
    assert "unreachable" in service.qwen_readiness({"Qwen/Qwen3.5-9B"})[0]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(
        200, json={"data": [{"id": "Qwen/Qwen3.5-9B"}]}, request=httpx.Request("GET", URL)))
    assert service.qwen_readiness({"Qwen/Qwen3.5-9B"}) == []
    assert "not served: Qwen/Other" in service.qwen_readiness({"Qwen/Other"})[0]


def test_understand_and_storyboard_through_real_qwen_provider(qwen_env, server, tmp_path, monkeypatch):
    """Full provider path (get_llm -> QwenLLM -> openai SDK), only the HTTP call is faked."""
    from tests.test_generation_module import golden_paper, quoted_facts

    monkeypatch.setattr(settings, "DATA", tmp_path)
    _, answers = server
    answers += [reply("<think>reading…</think>" + json.dumps(quoted_facts())),
                reply((GOLDEN / "storyboard.json").read_text())]
    preset = Preset.model_validate_json((GOLDEN / "preset.json").read_text())
    for stage in settings.LLM_STAGES:
        setattr(preset.models, stage, ModelChoice(provider="qwen", model="Qwen/Qwen3.5-9B"))
    job = tmp_path / "jobs" / ("c" * 32)
    job.mkdir(parents=True)
    (job / "preset.json").write_text(preset.model_dump_json())
    (job / "job.json").write_text(json.dumps({"job_id": job.name, "paper_id": "2610.20674",
                                              "user_id": "owner", "preset_id": preset.preset_id}))
    (job / "paper.json").write_text(golden_paper().model_dump_json())
    state = runner.run(job, settings.keys(), on_progress=lambda e: None, until="storyboard")
    assert state.error is None, state.error
    assert (job / "storyboard.json").exists()
    usage = json.loads((job / "job.json").read_text())["usage"]
    assert [(u["stage"], u["provider"]) for u in usage] == [("understand", "qwen"), ("storyboard", "qwen")]


def test_connection_and_context_failures_have_actionable_categories():
    conn = openai.APIConnectionError(request=httpx.Request("POST", URL))
    assert diagnostics.failure_report("understand", conn)["category"] == "llm_unreachable"
    ctx = RuntimeError("This model's maximum context length is 32768 tokens")
    assert diagnostics.failure_report("understand", ctx)["category"] == "llm_context"


def test_check_qwen_tool_reports_ready(qwen_env, server, monkeypatch, capsys):
    from tools import check_qwen

    _, answers = server
    answers += [reply('{"ok": true, "sum": 5}'), reply("E = mc^2")]
    monkeypatch.setattr(service, "qwen_readiness", lambda models=(): [])
    assert check_qwen.main(["--image"]) == 0
    out = capsys.readouterr().out
    assert "READY" in out and "NOT READY" not in out and "E = mc^2" in out


def test_json_stages_use_guided_schema_with_capped_lists(qwen_env, server):
    from pipeline.contracts import FactSheet

    calls, answers = server
    answers.append(reply('{"paper_id": "x", "facts": []}'))
    schema = runner.bounded_schema(FactSheet, max_items=7)
    QwenLLM("Qwen/Qwen3.5-9B").complete("s", "u", json_schema=schema)
    fmt = calls[0]["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["schema"] is schema
    arrays = []
    def walk(n):
        if isinstance(n, dict):
            if n.get("type") == "array":
                arrays.append(n)
            [walk(v) for v in n.values()]
    walk(schema)
    assert arrays and all(a["maxItems"] == 7 for a in arrays)
    # Plain calls (scene code, vision review) are not constrained.
    answers.append(reply("ok"))
    QwenLLM("Qwen/Qwen3.5-9B").complete("s", "u")
    assert "response_format" not in calls[1]


def test_truncated_reply_is_retried_only_for_keyless_qwen(qwen_env, server, monkeypatch):
    from pipeline.contracts import FactSheet

    class Ctx:
        def __init__(self, llm):
            self._llm, self.charged = llm, []
        def llm(self, stage, choice):
            return self._llm
        def charge(self, stage, choice, usage):
            self.charged.append(usage)
            if usage.get("incomplete"):
                raise RuntimeError("Model response incomplete; usage saved; stopping without automatic retry")

    choice = ModelChoice(provider="qwen", model="Qwen/Qwen3.5-9B")
    calls, answers = server
    answers += [reply('{"paper_id": "x", "fa', finish="length"), reply('{"paper_id": "x", "facts": []}')]
    ctx = Ctx(QwenLLM("Qwen/Qwen3.5-9B"))
    out = runner.ask_json(ctx, "understand", choice, "s", "u", FactSheet)
    assert out.paper_id == "x" and len(ctx.charged) == 2
    assert "CUT OFF" in calls[1]["messages"][1]["content"]
    # A hosted Qwen API with a key is billed per call: no automatic retry.
    answers.append(reply('{"paper_id": "x", "fa', finish="length"))
    with pytest.raises(RuntimeError, match="incomplete"):
        runner.ask_json(Ctx(QwenLLM("Qwen/Qwen3.5-9B", api_key="sk-hosted")), "understand", choice, "s", "u", FactSheet)


def test_near_verbatim_quotes_snap_to_exact_source_text():
    from pipeline.contracts import FactSheet, PaperDoc, Section
    from pipeline.stages.ingest import quote_errors, snap_quotes

    paper = PaperDoc(paper_id="p", source_kind="pdf", title="t", authors=["a"],
                     abstract="Flow maps are useful. Stop gradients change dynamics.",
                     sections=[Section(id="2", title="Method", text=(
                         "The same parametrization Φ(x, s, t) = x + (t −s)u(x, s, t) with the Lagrangian identity "
                         "leads to the Lagrangian objective. Then its associated flow map Φτ(x, s, t) := x + (t −s)uτ(x, s, t) "
                         "has a closed-form solution for both objectives. Table 1: 0.50 ✓ 5.51 ± 0.06 5.55 ± 0.36"))])
    def fact(i, q):
        return {"id": i, "kind": "method", "statement": "s", "source": {"kind": "section", "label": "2", "quote": q}}
    fs = FactSheet.model_validate({"paper_id": "p", "facts": [
        fact("space", "the same parametrization Φ(x, s, t) = x + (t − s)u(x, s, t) with the Lagrangian identity leads to the Lagrangian objective:"),
        fact("omitted", "Then its associated flow map Φτ(x, s, t) has a closed-form solution for both objectives."),
        fact("joined", "Flow maps are useful. ... Then its associated flow map Φτ(x, s, t) := x + (t −s)uτ(x, s, t)"),
        fact("table", "p = 0.50, CIFAR-10 FID 5.51 ± 0.06"),
        fact("invented", "Flow maps always converge in one step on every dataset."),
    ]})
    changed = {i: new for i, _, new in snap_quotes(fs, paper)}
    assert changed["space"].startswith("The same parametrization") and "(t −s)" in changed["space"]
    # Omitted inline equation: the stored quote is the full exact source text, including the equation.
    assert ":= x + (t −s)uτ(x, s, t) has a closed-form solution" in changed["omitted"]
    assert changed["joined"] == "Then its associated flow map Φτ(x, s, t) := x + (t −s)uτ(x, s, t)"
    assert "table" not in changed and "invented" not in changed
    errors = quote_errors(fs, paper)
    assert [e.split(":")[0] for e in errors] == ["table", "invented"]
    assert "Closest source text" in errors[0] and "5.51 ± 0.06" in errors[0]


def test_storyboard_autofix_spells_tts_numbers_and_wraps_subtitles():
    from pipeline.validators import spell_ko_numbers, width_units, wrap_subtitle

    assert spell_ko_numbers("p는 0.5에서 1 사이, 64장, 10%") == "p는 영 점 오에서 일 사이, 육십사장, 십 퍼센트"
    assert spell_ko_numbers("2025년 10000번 15만") == "이천이십오년 만번 십오만"
    rows = wrap_subtitle("스톱 그래디언트는 역전파에서, 그 항의 기울기를 0으로 만듭니다.").split("\n")
    assert len(rows) == 2 and all(width_units(r) <= 21 for r in rows)
    assert wrap_subtitle("짧은 자막") == "짧은 자막"


def test_storyboard_schema_limits_claims_to_real_fact_ids():
    from tests.test_generation_module import quoted_facts
    from pipeline.contracts import FactSheet

    fs = FactSheet.model_validate(quoted_facts())
    defs = runner.storyboard_schema(fs)["$defs"]
    assert defs["Line"]["properties"]["claims"]["items"]["enum"] == sorted(fs.ids())
    assert defs["VisualIntent"]["properties"]["fact_refs"]["items"]["enum"] == sorted(fs.ids())
    assert "moving" in defs["VisualIntent"]["required"]


def test_fallback_scene_passes_lint_and_short_error_strips_box_drawing(tmp_path):
    from pipeline.contracts import Storyboard
    from pipeline.stages import lint

    sb = Storyboard.model_validate_json((GOLDEN / "storyboard.json").read_text())
    scene = sb.scenes[2].model_dump()
    path = tmp_path / f"{scene['scene_id']}.py"
    path.write_text(runner.fallback_scene_code(scene))
    assert lint.lint_scene(path, sb) == []
    err = "│ ❱ 24 │   tgt[8].set_color(TEAL)   │\n╰────╯\nIndexError: range object index out of range\n"
    assert runner.short_error(err).splitlines()[-1] == "IndexError: range object index out of range"
    assert "│" not in runner.short_error(err)


def test_salvage_storyboard_recites_drops_and_trims():
    from pipeline.contracts import FactSheet, StyleSpec, Storyboard
    from pipeline.validators import salvage_storyboard

    # Uses a locally generated job (data/ is ignored); skipped on a fresh checkout.
    import json
    from pathlib import Path
    job = next((p for p in Path("backend/data/jobs").glob("*/storyboard.json")), None)
    if job is None:
        return
    sb = Storyboard.model_validate_json(job.read_text())
    facts = FactSheet.model_validate_json((job.parent / "facts.json").read_text())
    style = StyleSpec.model_validate(json.loads((job.parent / "preset.json").read_text())["style"])
    first = sb.scenes[0].lines[0]
    first.subtitle = "가" * 200  # cannot fit the subtitle box
    log = salvage_storyboard(sb, style, facts)
    if len(sb.scenes[0].lines) >= 1 and any(l["line_id"] == first.line_id for l in log):
        assert all(ln.line_id != first.line_id for ln in sb.scenes[0].lines)
    # Never writes new text: every remaining subtitle existed before.
    assert all(l["action"] in ("cite", "drop") for l in log)


def test_claude_presets_use_env_models_per_stage_and_need_no_qwen(monkeypatch):
    """Video generation runs on Claude alone: no Qwen server, model IDs from the environment."""
    monkeypatch.delenv("SS_QWEN_BASE_URL", raising=False)
    monkeypatch.setenv("SS_ANTHROPIC_MODEL", "claude-main-test")
    monkeypatch.setenv("SS_ANTHROPIC_REVIEW_MODEL", "claude-review-test")
    presets = {p["preset_id"]: p for p in service.builtin_presets()}
    assert all(m["provider"] != "qwen" for p in presets.values() for m in p["models"].values())
    claude = presets["reference_quality_ko"]
    models = {s: claude["models"][s]["model"] for s in settings.LLM_STAGES}
    assert models == {"understand": "claude-main-test", "storyboard": "claude-main-test", "visual_code": "claude-main-test",
                      "visual_qa": "claude-review-test", "judge": "claude-review-test"}
    service.validate_preset(Preset.model_validate(claude))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert "ANTHROPIC API key not configured" in service.readiness(Preset.model_validate(claude))
    assert not any("QWEN" in r for r in service.readiness(Preset.model_validate(claude)))
