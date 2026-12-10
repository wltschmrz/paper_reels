"""Structured failure reports so a failed generation can be diagnosed without reading raw logs.

`error.json` in the job folder holds: stage, exception type, redacted message and traceback,
a coarse category and an actionable hint. Secrets are scrubbed before anything is written.
"""

import datetime, json, re, subprocess, traceback
from pathlib import Path

ERROR_FILE = "error.json"

# (category, hint) chosen by the first matching rule.
_RULES = [
    (lambda s, e, m: isinstance(e, PermissionError) and "API key" in m or "no API key" in m,
     "config", "Set the provider key in backend/.env (never in src/ or VITE_*), then restart API and worker."),
    (lambda s, e, m: s == "ingest" and _is_http(e) and "404" in m,
     "source_not_found", "arXiv returned 404: check the identifier/version."),
    (lambda s, e, m: s == "ingest" and _is_http(e),
     "source_fetch", "Network or arXiv availability problem while downloading the paper; retry later."),
    (lambda s, e, m: s == "ingest",
     "source_parse", "The source could not be ingested; check the PDF/arXiv ID and size limits."),
    (lambda s, e, m: "single-pass budget" in m,
     "paper_too_large", "Paper text exceeds the single-pass prompt budget; chunked extraction is not implemented."),
    (lambda s, e, m: _is_provider_error(e) and type(e).__name__ in ("APIConnectionError", "APITimeoutError"),
     "llm_unreachable", "Model server did not answer (connection/timeout). For Qwen check SS_QWEN_BASE_URL, "
     "VPN/SSH tunnel and that vLLM is running; raise SS_QWEN_TIMEOUT_SEC for long papers."),
    (lambda s, e, m: re.search(r"maximum context length|context length|max_model_len|too many tokens", m, re.I),
     "llm_context", "Prompt+output exceed the served context window. Start vLLM with a larger --max-model-len "
     "or lower SS_QWEN_MAX_OUTPUT_TOKENS."),
    (lambda s, e, m: _is_provider_error(e) and re.search(r"\b(401|403)\b|authentication|permission", m, re.I),
     "llm_auth", "Provider rejected the key or model access; verify the key, workspace and model ID."),
    (lambda s, e, m: _is_provider_error(e) and re.search(r"\b429\b|rate.?limit|overloaded|529", m, re.I),
     "llm_rate_limit", "Provider rate limit/overload; retry the job later (usage so far is saved)."),
    (lambda s, e, m: _is_provider_error(e) or _is_http(e),
     "llm_api", "Provider API call failed; see message. Already-billed usage is kept in job.json."),
    (lambda s, e, m: "incomplete" in m,
     "llm_truncated", "Model output hit the token limit; usage saved, no automatic retry."),
    (lambda s, e, m: "no valid output" in m,
     "llm_output_invalid", "Model output failed JSON/schema/validator checks 3 times; see 'last problems'."),
    (lambda s, e, m: "lint failed" in m,
     "visual_code_lint", "Generated Manim code failed static lint 3 times; inspect scenes/<id>.py."),
    (lambda s, e, m: isinstance(e, TimeoutError) or "renderer did not return" in m,
     "renderer_unavailable", "Docker renderer / Windows bridge did not answer; make sure it is running."),
    (lambda s, e, m: "render failed" in m or s in ("preview_qa", "final_render"),
     "render", "Manim render failed inside the sandbox; stderr tail is in the message and render_report.json."),
    (lambda s, e, m: s == "narration",
     "tts", "Local TTS/ASR failed; check backend/models and sherpa-onnx installation."),
    (lambda s, e, m: s == "compose" or isinstance(e, subprocess.CalledProcessError),
     "compose", "FFmpeg composition failed; see the ffmpeg stderr tail."),
]


def _is_http(e):
    return type(e).__module__.split(".")[0] in ("httpx", "httpcore")


def _is_provider_error(e):
    return type(e).__module__.split(".")[0] in ("anthropic", "openai")


def redact(text: str, secrets) -> str:
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "[REDACTED]")
    # Defensive: provider-style keys that may have come from elsewhere.
    return re.sub(r"\b(sk-(?:ant-)?[A-Za-z0-9_-]{12,})", "[REDACTED]", text)


def failure_report(stage, exc: BaseException, secrets=()) -> dict:
    secrets = [s for s in secrets if s]
    message = str(exc) or type(exc).__name__
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        err = exc.stderr if isinstance(exc.stderr, str) else exc.stderr.decode(errors="replace")
        message += "\nstderr tail:\n" + "\n".join(err.strip().splitlines()[-12:])
    category, hint = "unknown", ""
    for rule, cat, h in _RULES:
        try:
            if rule(stage, exc, message):
                category, hint = cat, h
                break
        except Exception:
            continue
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return {
        "stage": stage,
        "error_type": f"{type(exc).__module__}.{type(exc).__name__}",
        "category": category,
        "hint": hint,
        "message": redact(message, secrets)[:4000],
        "traceback": redact("\n".join(tb.splitlines()[-40:]), secrets),
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def write_failure(job: Path, report: dict):
    tmp = job / (ERROR_FILE + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    tmp.replace(job / ERROR_FILE)


def clear_failure(job: Path):
    p = job / ERROR_FILE
    if p.exists():
        p.replace(job / "error.previous.json")


ARTIFACTS = [
    ("ingest", "paper.json"),
    ("understand", "facts.json"),
    ("storyboard", "storyboard.json"),
    ("narration", "narration.json"),
    ("visual_code", "scenes"),
    ("preview_qa", "render/preview/qa.json"),
    ("final_render", "render/final/render_report.json"),
    ("compose", "out/short.mp4"),
    ("validate", "out/validation.json"),
]


def collect(job: Path, secrets=(), log_lines=60) -> dict:
    """Everything an owner needs to see why a job failed, already redacted."""
    secrets = [s for s in secrets if s]
    err = job / ERROR_FILE
    log = job / "worker.log"
    render_errors = {}
    for q in ("preview", "final"):
        rr = job / "render" / q / "render_report.json"
        if rr.exists():
            errs = json.loads(rr.read_text()).get("errors", {})
            render_errors.update({f"{q}:{k}": redact(v[-2000:], secrets) for k, v in errs.items()})
    return {
        "error": json.loads(err.read_text()) if err.exists() else None,
        "artifacts": {stage: (job / path).exists() for stage, path in ARTIFACTS},
        "render_errors": render_errors,
        "log_tail": redact("\n".join(log.read_text(errors="replace").splitlines()[-log_lines:]), secrets)
        if log.exists() else "",
    }
