import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def resolved(name, default):
    p = Path(os.getenv(name, default))
    return p if p.is_absolute() else (ROOT / p).resolve()


DATA = resolved("SS_DATA_DIR", "data")
MODELS = resolved("SS_MODELS_DIR", "models")
os.environ["SS_MODELS_DIR"] = str(MODELS)
API_TOKEN = os.getenv("SS_API_TOKEN", "")
# Paper Q&A model service (backend/qa/server.py); empty = not connected.
QA_URL = os.getenv("SS_QA_URL", "").rstrip("/")
LLM_STAGES = ("understand", "storyboard", "visual_code", "visual_qa", "judge")


def qwen_url():
    return os.getenv("SS_QWEN_BASE_URL", "").strip().rstrip("/")


def keys():
    return {
        "openai": os.getenv("OPENAI_API_KEY", ""),
        "anthropic": os.getenv("ANTHROPIC_API_KEY", ""),
        # A self-hosted server needs no key; the server URL is what makes the provider usable.
        "qwen": (os.getenv("SS_QWEN_API_KEY", "") or "EMPTY") if qwen_url() else "",
    }


# Which Qwen model serves which stage. Unset roles fall back to the main model.
QWEN_ROLES = {"visual_code": "code", "visual_qa": "vision"}
# Claude: understand/storyboard/visual_code use SS_ANTHROPIC_MODEL, the reviews SS_ANTHROPIC_REVIEW_MODEL.
ANTHROPIC_ROLES = {"visual_qa": "review", "judge": "review"}


def model_choices():
    return [
        {"provider": "openai", "model": os.getenv("SS_OPENAI_MODEL", "gpt-6-astra")},
        {
            "provider": "anthropic",
            "model": os.getenv("SS_ANTHROPIC_MODEL", "claude-opus-5-5"),
            "role": "main",
        },
        {
            "provider": "anthropic",
            "model": os.getenv("SS_ANTHROPIC_REVIEW_MODEL", "claude-sonnet-5-5"),
            "role": "review",
        },
        *qwen_choices(),
    ]


def qwen_choices():
    if not qwen_url():
        return []
    main = os.getenv("SS_QWEN_MODEL", "Qwen/Qwen3.5-9B")
    out = [{"provider": "qwen", "model": main, "role": "main"}]
    for role, var in (("code", "SS_QWEN_CODE_MODEL"), ("vision", "SS_QWEN_VISION_MODEL")):
        model = os.getenv(var, "").strip()
        if model and model not in {c["model"] for c in out}:
            out.append({"provider": "qwen", "model": model, "role": role})
    return out
