"""Check a Qwen (OpenAI-compatible) server before generating: reachability, served models, JSON reply, image input.

Run from backend/:  PYTHONPATH=. ../.venv/bin/python -m tools.check_qwen [--image]
Reads SS_QWEN_* from backend/.env. Sends only a tiny synthetic prompt (no paper content).
"""

import argparse, json, sys, time

import pymupdf

from app import service, settings
from pipeline.providers.llm_qwen import QwenLLM


def tiny_png():
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=120)
    page.insert_text((20, 70), "E = mc^2", fontsize=28)
    return page.get_pixmap().tobytes("png")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", action="store_true", help="also test image input on the vision-role model")
    a = ap.parse_args(argv)
    if not settings.qwen_url():
        print("SS_QWEN_BASE_URL is not set in backend/.env"); return 2
    print("server:", settings.qwen_url())
    problems = service.qwen_readiness({c["model"] for c in settings.qwen_choices()})
    for p in problems:
        print("✗", p)
    if any("unreachable" in p for p in problems):
        return 1
    ok = not problems
    for c in settings.qwen_choices():
        llm = QwenLLM(c["model"], settings.keys()["qwen"])
        t = time.time()
        try:
            text, usage = llm.complete("Reply with JSON only.", 'Return {"ok": true, "sum": 2+3} as JSON.', max_tokens=200)
            parsed = json.loads(text[text.find("{"): text.rfind("}") + 1])
            print(f"✓ {c['role']:6} {c['model']}: {parsed} in {time.time() - t:.1f}s, usage {usage}")
        except Exception as e:
            ok = False
            print(f"✗ {c['role']:6} {c['model']}: {type(e).__name__}: {str(e)[:300]}")
    if a.image:
        vision = next((c for c in settings.qwen_choices() if c["role"] == "vision"), settings.qwen_choices()[0])
        try:
            text, _ = QwenLLM(vision["model"], settings.keys()["qwen"]).complete(
                "Answer briefly.", "What formula is written in the image?", images=[tiny_png()], max_tokens=100)
            print(f"✓ image  {vision['model']}: {text.strip()[:120]}")
        except Exception as e:
            ok = False
            print(f"✗ image  {vision['model']}: {type(e).__name__}: {str(e)[:300]}"
                  "\n  → visual_qa needs a vision model: set SS_QWEN_VISION_MODEL to a Qwen-VL model")
    print("READY" if ok else "NOT READY")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
