"""Model adapters with a per-paper prefix cache.

Both adapters take a full chat prompt (token ids) plus the length of its paper part.
The paper part's keys/values are computed once per paper and reused for every question
about it; only the question part and the answer are processed per request.
"""

import math
import time

import torch


class _PrefixCached:
    name = "model"
    family = ""

    def __init__(self):
        self.cache = None
        self.key = None
        self.cached_len = 0

    def chat_ids(self, system, user):
        raise NotImplementedError

    def _aligned(self, n):
        return n

    def _prefill(self, ids, n):
        raise NotImplementedError

    def use_prefix(self, key, ids, prefix_len):
        """Make the cache hold exactly the paper part of `ids` (computing it if new)."""
        n = self._aligned(prefix_len)
        if self.key != key or self.cache is None or self.cached_len != n:
            self.cache, self.key, self.cached_len = None, None, 0
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            t = time.time()
            self.cache = self._prefill(ids, n)
            self.key, self.cached_len = key, n
            return round(time.time() - t, 2)
        self.cache.crop(n)
        return 0.0


class LladaQA(_PrefixCached):
    """LLaDA2.1-mini with cached block-diffusion decoding (see qa.llada)."""

    family = "discrete diffusion"

    def __init__(self, path, n_gpu=None, dtype="float16", mode="quality", gen_length=768):
        super().__init__()
        from . import llada

        self.llada = llada
        self.tok, self.model = llada.load_model(path, getattr(torch, dtype), n_gpu or torch.cuda.device_count())
        self.name = "LLaDA2.1-mini"
        self.thresholds = {"quality": (0.7, 0.5), "speed": (0.5, 0.0)}[mode]
        self.gen_length = gen_length
        self.max_context = self.model.config.max_position_embeddings

    def chat_ids(self, system, user):
        return self.tok.apply_chat_template(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            add_generation_prompt=True, tokenize=True, return_dict=False,
        )

    def _aligned(self, n):
        return (n // 32) * 32

    def _prefill(self, ids, n):
        from transformers.cache_utils import DynamicCache

        cache = DynamicCache()
        x = torch.as_tensor(ids[:n], device=self.model.device)[None]
        self.llada.prefill(self.model, x, cache, 0, n)
        return cache

    def generate(self, ids):
        out, stats = self.llada.generate(
            self.model, ids, gen_length=self.gen_length, threshold=self.thresholds[0],
            editing_threshold=self.thresholds[1], cache=self.cache, cached_len=self.cached_len,
        )
        self.cache.crop(self.cached_len)
        return self.tok.decode(out, skip_special_tokens=True).strip(), stats


class HFCausalQA(_PrefixCached):
    """An autoregressive Hugging Face chat model (e.g. Qwen3-8B, non-thinking mode)."""

    family = "autoregressive"

    def __init__(self, path, n_gpu=None, dtype="float16", gen_length=768, chat_kwargs=None):
        super().__init__()
        from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer

        n_gpu = n_gpu or torch.cuda.device_count()
        cfg = AutoConfig.from_pretrained(path)
        per = math.ceil(cfg.num_hidden_layers / n_gpu)
        device_map = {"model.embed_tokens": 0, "model.rotary_emb": 0, "model.norm": n_gpu - 1, "lm_head": n_gpu - 1}
        device_map.update({f"model.layers.{i}": i // per for i in range(cfg.num_hidden_layers)})
        self.tok = AutoTokenizer.from_pretrained(path)
        self.model = AutoModelForCausalLM.from_pretrained(
            path, dtype=getattr(torch, dtype), device_map=device_map, attn_implementation="sdpa"
        ).eval()
        self.name = path.rstrip("/").split("/")[-1]
        self.gen_length = gen_length
        self.chat_kwargs = {"enable_thinking": False} if chat_kwargs is None else chat_kwargs
        self.max_context = min(cfg.max_position_embeddings, 32768)

    def chat_ids(self, system, user):
        return self.tok.apply_chat_template(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            add_generation_prompt=True, tokenize=True, return_dict=False, **self.chat_kwargs,
        )

    @torch.no_grad()
    def _prefill(self, ids, n, chunk=4096):
        from transformers.cache_utils import DynamicCache

        cache = DynamicCache()
        x = torch.as_tensor(ids[:n], device=self.model.device)[None]
        for s in range(0, n, chunk):  # causal chunks; no logits for the paper part
            self.model.model(input_ids=x[:, s : s + chunk], past_key_values=cache, use_cache=True)
        return cache

    @torch.no_grad()
    def generate(self, ids):
        t0 = time.time()
        x = torch.as_tensor(ids, device=self.model.device)[None]
        out = self.model.generate(
            input_ids=x, attention_mask=torch.ones_like(x), past_key_values=self.cache,
            max_new_tokens=self.gen_length, do_sample=False, temperature=None, top_p=None, top_k=None,
        )[0, x.shape[1]:]
        self.cache.crop(self.cached_len)
        if x.is_cuda:
            torch.cuda.synchronize()
        n = int((out != self.tok.pad_token_id).sum())
        stats = {"prompt_tokens": len(ids), "answer_tokens": n, "total_s": round(time.time() - t0, 2)}
        return self.tok.decode(out, skip_special_tokens=True).strip(), stats


def load(kind, path, **kw):
    return {"llada": LladaQA, "hf": HFCausalQA}[kind](path, **kw)
