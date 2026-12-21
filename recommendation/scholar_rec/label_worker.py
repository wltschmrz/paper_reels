"""Stand-alone LLM labelling worker (runs inside an environment that has vLLM or transformers).

Usage: python label_worker.py IN.jsonl OUT.jsonl --model Qwen/Qwen3.5-9B [--fields a,b,c]
Input rows:  {"id", "title", "abstract"}
Output rows: {"id", "field", "subfield", "sub_subfield", "keywords": [...], "method", "key_sentence"}

The prompt follows Scholar Inbox App. 6.1 (Listing 1): Task / Additional Note / Format / Title & Abstract,
format given once right before the data, "None" for empty fields. A `key_sentence` line is added
for the highlighted sentence in the digest (the paper does not describe how it selects it).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

PROMPT = """### Task
You are given the title and abstract of a scientific paper. Classify the paper into a field, a subfield and a sub-subfield, extract keywords and the name of the main method, and copy the single sentence of the abstract that best states the paper's core contribution. Follow the format strictly and do not add any commentary.

### Additional Note
field_of_Paper must be exactly one of: {fields}.
subfield and sub_subfield should be short, commonly used research-area names (e.g. "Computer Vision" > "Video Generation", "Condensed Matter Physics" > "Superconductivity").
keywords are 3-5 comma-separated words or short phrases. method_name_shortname is the name/acronym of the main technique or model proposed in the abstract. key_sentence must be copied verbatim from the abstract.
If a field does not apply, write None.

### Format
field_of_Paper: <field>
subfield: <subfield>
sub_subfield: <sub-subfield>
keywords: <keyword 1>, <keyword 2>, <keyword 3>
method_name_shortname: <method name or None>
key_sentence: <one sentence copied from the abstract>

### Title & Abstract
Title: {title}
Abstract: {abstract}"""

KEYS = {"field_of_paper": "field", "subfield": "subfield", "sub_subfield": "sub_subfield",
        "keywords": "keywords", "method_name_shortname": "method", "key_sentence": "key_sentence"}


def parse(text: str) -> dict:
    out = {v: None for v in KEYS.values()}
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    for line in text.splitlines():
        m = re.match(r"\s*[*#-]*\s*([A-Za-z_ ]+?)\s*[*]*\s*:\s*(.*)$", line)
        if not m:
            continue
        k = m.group(1).strip().lower().replace(" ", "_")
        if k in KEYS:
            v = m.group(2).strip().strip("*").strip()
            if v.lower() in ("none", "n/a", "", "<method name or none>"):
                v = None
            out[KEYS[k]] = v
    kw = out["keywords"]
    out["keywords"] = [k.strip().strip(".") for k in kw.split(",") if k.strip()][:6] if kw else []
    return out


def build_prompts(rows, fields, tok):
    prompts = []
    for r in rows:
        msg = PROMPT.format(fields=", ".join(fields), title=r["title"], abstract=r["abstract"][:3500])
        # enable_thinking=False: Qwen3/3.5 templates otherwise emit a <think> block; older templates ignore it
        prompts.append(tok.apply_chat_template([{"role": "user", "content": msg}], tokenize=False,
                                               add_generation_prompt=True, enable_thinking=False))
    return prompts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inp")
    ap.add_argument("out")
    ap.add_argument("--model", default="Qwen/Qwen3.5-9B")
    ap.add_argument("--fields", default="")
    ap.add_argument("--gpu-mem", type=float, default=float(os.environ.get("SR_VLLM_GPU_MEM", 0.35)))
    ap.add_argument("--backend", default="auto", choices=["auto", "vllm", "hf"])
    a = ap.parse_args()
    rows = [json.loads(l) for l in open(a.inp)]
    fields = [f for f in a.fields.split(",") if f]
    if not rows:
        open(a.out, "w").close()
        return
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(a.model)
    prompts = build_prompts(rows, fields, tok)
    backend = a.backend
    if backend == "auto":
        try:
            import vllm  # noqa: F401
            backend = "vllm"
        except Exception:
            backend = "hf"
    texts: list[str] = []
    if backend == "vllm":
        from vllm import LLM, SamplingParams

        gpu_mem, max_seqs = a.gpu_mem, 1024
        try:  # shared GPU: never ask for more than is free right now (vLLM refuses to start otherwise)
            import torch

            free, total = torch.cuda.mem_get_info()
            if free / total - 0.02 < gpu_mem:
                gpu_mem = max(0.12, free / total - 0.02)
                max_seqs = 128  # Qwen3.5's Mamba layers need one cache block per running sequence
                print(f"[label_worker] only {free / 2**30:.0f} GiB free: gpu_memory_utilization={gpu_mem:.2f}", file=sys.stderr)
        except Exception:
            pass
        kw = dict(model=a.model, gpu_memory_utilization=gpu_mem, max_model_len=4096, dtype="bfloat16",
                  enable_prefix_caching=True, max_num_seqs=max_seqs)
        try:  # natively multimodal checkpoints (e.g. Qwen3.5): text only, skip vision memory profiling
            llm = LLM(**kw, limit_mm_per_prompt={"image": 0, "video": 0})
        except Exception:
            llm = LLM(**kw)
        outs = llm.generate(prompts, SamplingParams(temperature=0.0, max_tokens=256))
        texts = [o.outputs[0].text for o in outs]
    else:
        import torch
        from transformers import AutoModelForCausalLM

        tok.padding_side = "left"
        model = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=torch.bfloat16, device_map="cuda")
        for i in range(0, len(prompts), 32):
            enc = tok(prompts[i:i + 32], return_tensors="pt", padding=True).to("cuda")
            with torch.no_grad():
                gen = model.generate(**enc, max_new_tokens=256, do_sample=False)
            texts += tok.batch_decode(gen[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)
            print(f"hf {i + 32}/{len(prompts)}", file=sys.stderr, flush=True)
    with open(a.out, "w") as f:
        for r, t in zip(rows, texts):
            d = parse(t)
            d["id"] = r["id"]
            f.write(json.dumps(d, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
