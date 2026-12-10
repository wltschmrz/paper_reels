#!/bin/bash
# Four runs on the same 2 GPUs: {LLaDA2.1-mini, Qwen3-8B} x {grounded, plain}, flowmap + curated sets.
# Usage (inside a GPU reservation, from the repo root):
#   CUDA_VISIBLE_DEVICES=<uuid0>,<uuid1> PY=ENV/bin/python LLADA=... QWEN=... bash backend/experiments/dllm_qa_runs/run_eval.sh
set -u
R=backend/experiments/dllm_qa_runs
export PYTHONPATH=backend PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True HF_HUB_OFFLINE=1
for spec in "llada $LLADA grounded" "llada $LLADA plain" "hf $QWEN grounded" "hf $QWEN plain"; do
  set -- $spec
  name=$([ "$1" = llada ] && echo llada21mini || echo qwen3_8b)
  $PY -u backend/experiments/dllm_qa.py --backend $1 --model $2 --pipeline $3 --set flowmap curated \
      --out $R/eval_${name}_$3.json > $R/eval_${name}_$3.log 2>&1
  echo "finished $name $3 exit=$?"
done
