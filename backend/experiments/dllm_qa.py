"""Paper Q&A with LLaDA2.1-mini (discrete diffusion LLM): feasibility runner.

The model card's `model.generate` re-runs the whole sequence (paper + answer) at every
denoising step and has no KV cache, which is impractical with a ~23K-token paper in the
prompt. This module keeps the same block-diffusion sampling rule (threshold transfer +
token editing, as in the model card's generate) but caches the keys/values of finished
blocks: under the block-causal mask a finished block never attends to later blocks, so
its cached keys/values are exact.

Tested with transformers 5.1.0 and torch 2.8. The remote modeling code calls
`create_bidirectional_mask(inputs_embeds=...)`, a keyword that 5.1.0 does not accept, so
the call is replaced by a pass-through and every forward here supplies its own mask.
5.1.0 also builds the RoPE base from the config class default (1e4) instead of
config.json (6e5); load_model fixes it, otherwise answers come out garbled.

Setup (separate env; not part of backend/requirements.txt):
    uv venv -p 3.11 ENV && uv pip install --python ENV/bin/python \
        torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
    uv pip install --python ENV/bin/python transformers==5.1.0 accelerate safetensors pymupdf
Run (2x 24 GB GPUs, fp16; reserve them first):
    ENV/bin/python backend/experiments/dllm_qa.py --model PATH/LLaDA2.1-mini \
        --paper-pdf paper.pdf --questions backend/experiments/dllm_qa_runs/flowmap_questions.json \
        --out result.json
"""

import argparse
import json
import math
import re
import sys
import time
from pathlib import Path

import torch

MASK_ID = 156895
EOS_ID = 156892

SYSTEM_PROMPT = (
    "You are ScholarShorts AI. You answer readers' questions about one research paper, "
    "whose full text is given to you. Answer only from the paper. Point to the section, "
    "theorem, equation, table or page that supports the answer. If the paper does not "
    "contain the answer, say so plainly instead of guessing. Answer in English, in at most "
    "150 words."
)


def split_device_map(n_layers, n_gpu):
    """Even layer split: embeddings on the first GPU, final norm + LM head on the last.

    `device_map="auto"` with a memory cap pushed some layers to disk on 2x24 GB cards,
    which makes every denoising step read weights from disk.
    """
    per = math.ceil(n_layers / n_gpu)
    dm = {"model.word_embeddings": 0, "model.rotary_emb": 0,
          "model.norm": n_gpu - 1, "lm_head": n_gpu - 1}
    dm.update({f"model.layers.{i}": i // per for i in range(n_layers)})
    return dm


def load_model(path, dtype=torch.float16, n_gpu=1):
    from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(path, trust_remote_code=True)
    cfg = AutoConfig.from_pretrained(path, trust_remote_code=True)
    # transformers 5.1 fills `rope_parameters` from the config class default (theta 1e4)
    # instead of config.json (6e5); the rotary code reads rope_parameters, so fix it here.
    cfg.rope_parameters = {**(cfg.rope_parameters or {}), "rope_type": "default",
                           "rope_theta": cfg.rope_theta,
                           "partial_rotary_factor": cfg.partial_rotary_factor}
    model = AutoModelForCausalLM.from_pretrained(
        path,
        config=cfg,
        trust_remote_code=True,
        dtype=dtype,
        device_map=split_device_map(cfg.num_hidden_layers, n_gpu),
        attn_implementation="sdpa",
    ).eval()
    assert all(isinstance(d, int) or str(d).startswith("cuda") for d in model.hf_device_map.values())
    patch_mask(model)
    return tok, model


def patch_mask(model):
    """Make the remote code use the mask we pass (or none) unchanged."""
    module = sys.modules[model.__class__.__module__]
    module.create_bidirectional_mask = lambda *a, attention_mask=None, **k: attention_mask


def block_causal_bias(q_start, q_end, block, dtype, device):
    """Additive mask for queries [q_start, q_end) over keys [0, q_end): block i sees blocks <= i."""
    qb = torch.arange(q_start, q_end, device=device) // block
    kb = torch.arange(0, q_end, device=device) // block
    allowed = kb[None, :] <= qb[:, None]
    bias = torch.zeros(allowed.shape, dtype=dtype, device=device)
    return bias.masked_fill(~allowed, torch.finfo(dtype).min)[None, None]


def _positions(start, end, device):
    return torch.arange(start, end, device=device)[None]


def _sample(logits, temperature):
    logits = logits.float()
    # Never "unmask" into the mask token itself; otherwise a block can stall forever.
    logits[..., MASK_ID] = -float("inf")
    if temperature == 0.0:
        probs = torch.softmax(logits, dim=-1)
        tok = probs.argmax(dim=-1)
    else:
        probs = torch.softmax(logits / temperature, dim=-1)
        tok = torch.multinomial(probs, 1).squeeze(-1)
    return tok, probs.gather(-1, tok[:, None]).squeeze(-1)


@torch.no_grad()
def prefill(model, ids, cache, start, end, block=32, chunk=1024):
    """Append keys/values for tokens [start, end) (block-aligned) to the cache."""
    assert start % block == 0 and end % block == 0 and chunk % block == 0
    dev = model.device
    dtype = model.dtype
    for s in range(start, end, chunk):
        e = min(s + chunk, end)
        model.model(
            input_ids=ids[:, s:e],
            position_ids=_positions(s, e, dev),
            past_key_values=cache,
            use_cache=True,
            attention_mask=block_causal_bias(s, e, block, dtype, dev),
        )


@torch.no_grad()
def generate(
    model,
    prompt_ids,
    gen_length=1024,
    block=32,
    threshold=0.7,
    editing_threshold=0.5,
    max_post_steps=16,
    temperature=0.0,
    num_to_transfer=1,
    eos_early_stop=True,
    cache=None,
    cached_len=0,
    prefill_chunk=1024,
):
    """Block-diffusion decoding with a prefix KV cache.

    `cache`, if given, must already hold the first `cached_len` tokens of `prompt_ids`
    (block-aligned). On return the cache holds more tokens; crop it back to reuse it.
    Defaults are the model card's Quality Mode (threshold 0.7, editing 0.5).
    """
    from transformers.cache_utils import DynamicCache

    dev = model.device
    prompt_ids = torch.as_tensor(prompt_ids, device=dev).view(1, -1)
    P = prompt_ids.shape[1]
    n_blocks = math.ceil((P + gen_length) / block)
    x = torch.full((1, n_blocks * block), MASK_ID, dtype=torch.long, device=dev)
    x[:, :P] = prompt_ids
    full_prompt_blocks = P // block
    if cache is None:
        cache, cached_len = DynamicCache(), 0
    assert cached_len % block == 0 and cached_len <= full_prompt_blocks * block
    assert cache.get_seq_length() == cached_len

    t0 = time.time()
    prefill(model, x, cache, cached_len, full_prompt_blocks * block, block, prefill_chunk)
    if dev.type == "cuda":
        torch.cuda.synchronize()
    t_prefill = time.time() - t0

    nfe = 0
    for nb in range(full_prompt_blocks, n_blocks):
        s, e = nb * block, (nb + 1) * block
        pos = _positions(s, e, dev)
        is_prompt = torch.arange(s, e, device=dev) < P
        post_steps = 0
        while True:
            old = x[0, s:e].clone()
            active = old == MASK_ID
            if not active.any():
                post_steps += 1
            if post_steps > max_post_steps:
                break
            # The block attends to every cached token and to itself (bidirectionally).
            logits = model(
                input_ids=x[:, s:e],
                position_ids=pos,
                past_key_values=cache,
                use_cache=True,
                attention_mask=None,
            ).logits[0]
            nfe += 1
            x0, p = _sample(logits, temperature)

            transfer = torch.zeros_like(active)
            if active.any():
                conf = torch.where(active, p, torch.full_like(p, -float("inf")))
                high = (conf > threshold) & active
                if high.sum().item() >= num_to_transfer:
                    transfer = high
                else:
                    k = min(num_to_transfer, int(active.sum().item()))
                    transfer[torch.topk(conf, k).indices] = True
            edit = (~active) & (~is_prompt) & (p > editing_threshold) & (x0 != old)
            changed = transfer | edit
            if changed.any():
                x[0, s:e][changed] = x0[changed]
                cache.crop(s)  # this block's keys/values are stale now
            if not active.any() and not edit.any():
                break
        if cache.get_seq_length() != e:  # store the final keys/values of this block
            cache.crop(s)
            model.model(
                input_ids=x[:, s:e],
                position_ids=pos,
                past_key_values=cache,
                use_cache=True,
                attention_mask=None,
            )
        if eos_early_stop:
            gen = x[0, P:e]
            if not (gen == MASK_ID).any() and (gen == EOS_ID).any():
                break

    out = x[0, P : P + gen_length]
    eos = (out == EOS_ID).nonzero()
    if len(eos):
        out = out[: eos[0].item()]
    if dev.type == "cuda":
        torch.cuda.synchronize()
    stats = {
        "prompt_tokens": P,
        "answer_tokens": int(out.numel()),
        "nfe": nfe,
        "prefill_s": round(t_prefill, 2),
        "total_s": round(time.time() - t0, 2),
    }
    return out.tolist(), stats


def pdf_text(pdf_path, tables=True):
    """Page text with [page N] markers; optionally each detected table re-emitted as rows.

    Plain PDF text flattens a table into one cell per line, which the model misreads
    (it picked a CIFAR-10 cell for an FFHQ question); row-wise markdown keeps the grid.
    """
    import pymupdf

    out = []
    for i, page in enumerate(pymupdf.open(pdf_path)):
        out.append(f"[page {i + 1}]\n{page.get_text()}")
        if tables:
            for t in page.find_tables().tables:
                md = re.sub(r"\*\*|_", "", t.to_markdown()).replace("<br>", " ")
                out.append(f"[table on page {i + 1}, one row per line]\n{md.strip()}\n")
    return "\n".join(out)


def paper_context(pdf_text):
    """Readable paper text with [page N] markers; drops running headers and the reference list."""
    text = re.sub(r"^Preprint\. Work in progress\.\n", "", pdf_text, flags=re.M)
    m = re.search(r"^REFERENCES\n", text, flags=re.M)
    a = re.search(r"^\[page \d+\]\n(?=A\nADDITIONAL|A\n[A-Z])", text[m.end():], flags=re.M) if m else None
    if m and a:
        text = text[: m.start()] + "[references omitted]\n\n" + text[m.end() + a.start():]
    return text


def build_prompt(tok, paper, question):
    user = (
        "<paper>\n" + paper + "\n</paper>\n\n"
        "Answer the reader's question about the paper above.\n"
        "Question: " + question
    )
    return tok.apply_chat_template(
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
        add_generation_prompt=True,
        tokenize=True,
        return_dict=False,
    )


def common_prefix_len(seqs):
    n = 0
    for col in zip(*seqs):
        if len(set(col)) > 1:
            break
        n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--paper-text", help="text extracted from the PDF with [page N] markers")
    src.add_argument("--paper-pdf", help="PDF; tables are re-emitted row by row")
    ap.add_argument("--questions", required=True, help="JSON list of {id, question}")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dtype", choices=("float16", "bfloat16"), default="float16")
    ap.add_argument("--gen-length", type=int, default=768)
    ap.add_argument("--mode", choices=("quality", "speed"), default="quality")
    args = ap.parse_args(argv)

    n_gpu = torch.cuda.device_count()
    assert n_gpu >= 1, "no visible GPU"
    dtype = getattr(torch, args.dtype)
    t = time.time()
    tok, model = load_model(args.model, dtype, n_gpu)
    print(json.dumps({"loaded_s": round(time.time() - t, 1), "gpus": n_gpu, "dtype": args.dtype,
                      "device_map": sorted(set(str(v) for v in model.hf_device_map.values()))}), flush=True)

    # fp16 sanity check: the weights were trained in bf16, so watch for overflow.
    peak = []
    hooks = [layer.register_forward_hook(lambda m, i, o: peak.append(o[0].detach().abs().amax().float().item()))
             for layer in model.model.layers]
    ids = tok.apply_chat_template([{"role": "user", "content": "Calculate 1+5-28*0.5-200=?"}],
                                  add_generation_prompt=True, tokenize=True, return_dict=False)
    out, stats = generate(model, ids, gen_length=256)
    for h in hooks:
        h.remove()
    finite = all(math.isfinite(v) for v in peak)
    print(json.dumps({"sanity_answer": tok.decode(out, skip_special_tokens=True), "expected": -208,
                      "max_abs_hidden": max(peak), "finite": finite, **stats}, ensure_ascii=False), flush=True)
    if not finite:
        raise SystemExit("non-finite activations; rerun with --dtype bfloat16")

    raw = pdf_text(args.paper_pdf) if args.paper_pdf else Path(args.paper_text).read_text()
    paper = paper_context(raw)
    questions = json.loads(Path(args.questions).read_text())
    prompts = [build_prompt(tok, paper, q["question"]) for q in questions]
    thresholds = {"quality": (0.7, 0.5), "speed": (0.5, 0.0)}[args.mode]

    # The paper comes first, so all questions share its keys/values.
    from transformers.cache_utils import DynamicCache

    shared = (common_prefix_len(prompts) // 32) * 32
    cache = DynamicCache()
    t = time.time()
    prefill(model, torch.as_tensor(prompts[0][:shared], device=model.device)[None], cache, 0, shared)
    torch.cuda.synchronize()
    shared_prefill_s = round(time.time() - t, 1)
    print(json.dumps({"shared_prefix_tokens": shared, "shared_prefill_s": shared_prefill_s}), flush=True)

    results = []
    for q, ids in zip(questions, prompts):
        cache.crop(shared)
        out, stats = generate(
            model, ids, gen_length=args.gen_length, threshold=thresholds[0],
            editing_threshold=thresholds[1], cache=cache, cached_len=shared,
        )
        answer = tok.decode(out, skip_special_tokens=True).strip()
        stats["tokens_per_s"] = round(stats["answer_tokens"] / max(stats["total_s"], 1e-6), 1)
        stats["max_mem_gib"] = [round(torch.cuda.max_memory_allocated(i) / 2**30, 1) for i in range(n_gpu)]
        results.append({**q, "answer": answer, "stats": stats})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
        Path(args.out).write_text(json.dumps(
            {"model": args.model, "dtype": args.dtype, "mode": args.mode,
             "shared_prefix_tokens": shared, "shared_prefill_s": shared_prefill_s,
             "results": results}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
