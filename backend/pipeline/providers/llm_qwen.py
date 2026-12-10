"""Qwen through any OpenAI-compatible Chat Completions server (vLLM, SGLang, Ollama, LM Studio, hosted APIs).

Configured only through server env (backend/.env):
  SS_QWEN_BASE_URL            e.g. http://gpu-host:8000/v1   (required)
  SS_QWEN_API_KEY             optional; local vLLM usually needs none
  SS_QWEN_MAX_OUTPUT_TOKENS   cap on max_tokens so prompt+output fits the served context (default 16384)
  SS_QWEN_THINKING            "1" to keep Qwen3 thinking mode on (default off: faster, cleaner JSON)
  SS_QWEN_TIMEOUT_SEC         request timeout (default 900; long papers on a shared GPU are slow)
Prompt cache flags are ignored here; vLLM's automatic prefix caching reuses the stable prefix.
"""

import base64
import os
import re

from openai import OpenAI

THINK = re.compile(r"<think>.*?</think>\s*", re.S)


def base_url():
    return os.getenv("SS_QWEN_BASE_URL", "").strip().rstrip("/")


class QwenLLM:
    def __init__(self, model, api_key="", temperature=None):
        if not base_url():
            raise PermissionError("no API key for provider qwen: SS_QWEN_BASE_URL is not configured")
        self.client = OpenAI(
            base_url=base_url(),
            api_key=api_key or "EMPTY",
            timeout=float(os.getenv("SS_QWEN_TIMEOUT_SEC", "900")),
            max_retries=0,
        )
        self.model = model
        self.temperature = temperature
        self.cap = int(os.getenv("SS_QWEN_MAX_OUTPUT_TOKENS", "16384"))
        self.thinking = os.getenv("SS_QWEN_THINKING", "0") == "1"

    def complete(self, system, user, images=None, max_tokens=8000):
        if images:
            content = [{"type": "text", "text": str(user)}] + [
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + base64.b64encode(b).decode()}}
                for b in images
            ]
        else:
            content = str(user)
        kwargs = {}
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        r = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": str(system)}, {"role": "user", "content": content}],
            max_tokens=min(max_tokens, self.cap),
            # Qwen3 chat template switch; servers that do not know it ignore extra_body fields.
            extra_body={"chat_template_kwargs": {"enable_thinking": self.thinking}},
            **kwargs,
        )
        choice = r.choices[0]
        text = THINK.sub("", choice.message.content or "")
        u = r.usage
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0 if u else 0
        return text, {
            "input_tokens": (u.prompt_tokens - cached) if u else 0,
            "cache_read_tokens": cached,
            "cache_write_tokens": 0,
            "output_tokens": u.completion_tokens if u else 0,
            "incomplete": choice.finish_reason == "length",
        }
