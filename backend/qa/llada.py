"""LLaDA2.1-mini (discrete diffusion LLM): loading and cached block-diffusion decoding.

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
"""

import math
import sys
import time

import torch

MASK_ID = 156895
EOS_ID = 156892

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
