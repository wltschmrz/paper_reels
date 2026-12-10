"""Paper Q&A evaluation runner: LLaDA2.1-mini (diffusion) or an autoregressive model.

Sets:
  flowmap  six questions on arXiv:2610.20674 (dllm_qa_runs/flowmap_questions.json)
  curated  the curated example question of each of the 21 papers (src/data/paperInsights.json)
Pipelines: plain (paper text only) or grounded (table cells, excerpts, verification);
see qa/engine.py.

Setup (separate env; not part of backend/requirements.txt):
    uv venv -p 3.11 ENV && uv pip install --python ENV/bin/python \\
        torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
    uv pip install --python ENV/bin/python transformers==5.1.0 accelerate safetensors pymupdf fastapi uvicorn
Run (2x 24 GB GPUs; reserve them first), from the repo root:
    PYTHONPATH=backend ENV/bin/python backend/experiments/dllm_qa.py --backend llada \\
        --model PATH/LLaDA2.1-mini --set flowmap curated --out result.json
PDFs are read from .cache/papers/<id>.pdf (`npm run papers:sync`).
"""

import argparse
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = Path(__file__).resolve().parent / "dllm_qa_runs"


def questions(sets):
    out = []
    if "tables" in sets:
        for q in json.loads((RUNS / "table_questions.json").read_text()):
            out.append({"set": "tables", **q})
    if "flowmap" in sets:
        for q in json.loads((RUNS / "flowmap_questions.json").read_text()):
            out.append({"set": "flowmap", "paper_id": "2610.20674", **q})
    if "curated" in sets:
        for pid, d in json.loads((ROOT / "src/data/paperInsights.json").read_text()).items():
            out.append({"set": "curated", "paper_id": pid, "id": f"curated_{pid}",
                        "question": d["sampleQuestion"], "reference": d["sampleAnswer"]})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backend", choices=("llada", "hf"), required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--set", nargs="+", choices=("flowmap", "curated", "tables"), default=["flowmap"])
    ap.add_argument("--column-summaries", choices=("on", "off", "both"), default="on",
                    help="grounded only: sorted table columns in the excerpts; both = answer twice")
    ap.add_argument("--pipeline", choices=("plain", "grounded", "verified"), default="verified")
    ap.add_argument("--mode", choices=("quality", "speed"), default="quality", help="LLaDA only")
    ap.add_argument("--gen-length", type=int, default=768)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    import torch
    from qa import models
    from qa.engine import QAEngine

    t = time.time()
    kw = {"gen_length": args.gen_length}
    if args.backend == "llada":
        kw["mode"] = args.mode
    model = models.load(args.backend, args.model, **kw)
    meta = {"backend": args.backend, "model": model.name, "pipeline": args.pipeline,
            "mode": args.mode if args.backend == "llada" else None, "loaded_s": round(time.time() - t, 1),
            "gpus": [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]}
    print(json.dumps(meta), flush=True)

    engine = QAEngine(model, ROOT / ".cache/papers", pipeline=args.pipeline)
    results = []
    conditions = {"on": [True], "off": [False], "both": [False, True]}[args.column_summaries]
    for q in questions(args.set):
        for summaries in conditions:
            engine.column_summaries = summaries
            r = engine.answer(q["paper_id"], q["question"])
            r.update({k: q[k] for k in ("set", "id", "reference")}, column_summaries=summaries)
            results.append(r)
            print(json.dumps({"id": q["id"], "column_summaries": summaries, "answer": r["answer"],
                              "unverified": [a["unverified"] for a in r["attempts"]], "seconds": r["seconds"]},
                             ensure_ascii=False), flush=True)
            Path(args.out).write_text(json.dumps({**meta, "results": results}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
