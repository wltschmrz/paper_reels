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
