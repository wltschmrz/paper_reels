"""Paper -> Short from the command line, reusing the API's registry, presets, queue and runner.

Examples (run from backend/, with PYTHONPATH=.):
  # 1) import only (no LLM cost)
  python -m tools.generate_short --arxiv 2401.12345 --import-only
  python -m tools.generate_short --pdf paper.pdf --source-url https://openreview.net/forum?id=XYZ --import-only
  # 2) paid probe: Claude understand + storyboard only, no generated code is executed
  python -m tools.generate_short --arxiv 2401.12345 --until storyboard --yes
  # 3) full generation: enqueue for the worker (Docker renderer / Windows bridge required)
  python -m tools.generate_short --arxiv 2401.12345 --preset reference_quality_ko --yes

Partial probes run in-process under DATA/probes/<id>; full runs go through the same SQLite
queue as the web UI so the worker's sandbox, cancel and timeout handling apply unchanged.
"""

import argparse, json, sys, uuid
from pathlib import Path

from app import db, service, papers, settings
from app.settings import keys
from pipeline.contracts import Preset
from pipeline.runner import STAGES, run

LLM_FREE = {"ingest"}


def load_preset(name):
    for p in service.builtin_presets():
        if p["preset_id"] == name or p.get("name") == name:
            return service.validate_preset(Preset.model_validate(p))
    available = ", ".join(p["preset_id"] for p in service.builtin_presets())
    raise SystemExit(f"Unknown preset {name!r}. Available: {available}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--arxiv", help="arXiv ID or arxiv.org abs/pdf URL")
    src.add_argument("--pdf", type=Path, help="local PDF file")
    src.add_argument("--paper-id", help="already imported/catalogue paper ID")
    ap.add_argument("--source-url", default="", help="original URL of the PDF (required with --pdf)")
    ap.add_argument("--title", default="", help="title override for --pdf")
    ap.add_argument("--preset", default="reference_quality_ko")
    ap.add_argument("--import-only", action="store_true")
    ap.add_argument("--until", choices=[s for s, _ in STAGES], help="run in-process and stop after this stage")
    ap.add_argument("--yes", action="store_true", help="confirm that paid LLM calls may be made")
    a = ap.parse_args(argv)

    if a.arxiv:
        record = papers.import_arxiv(a.arxiv)
    elif a.pdf:
        record = papers.import_pdf(a.pdf.read_bytes(), source_url=a.source_url, title=a.title or None)
    else:
        if not papers.known(a.paper_id):
            raise SystemExit(f"{a.paper_id} is not in the catalogue or imported papers")
        record = papers.get(a.paper_id) or {"id": a.paper_id, "catalogue": True}
    print(json.dumps({k: record.get(k) for k in ("id", "title", "source", "url", "pages", "catalogue")},
                     ensure_ascii=False))
    if a.import_only:
        return 0

    preset = load_preset(a.preset)
    paid = a.until not in LLM_FREE
    if paid and not a.yes:
        raise SystemExit("This makes paid LLM calls. Re-run with --yes to confirm.")

    if a.until:
        missing = sorted({getattr(preset.models, s).provider for s in ("understand", "storyboard")} - {
            p for p, k in keys().items() if k})
        if paid and missing:
            raise SystemExit(f"Missing API key for {missing}; set it in backend/.env")
        folder = settings.DATA / "probes" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        (folder / "preset.json").write_text(preset.model_dump_json(indent=1))
        (folder / "job.json").write_text(json.dumps({"job_id": folder.name, "paper_id": record["id"],
                                                     "user_id": "owner", "preset_id": preset.preset_id}))
        state = run(folder, keys(), on_progress=lambda e: print(json.dumps(e), flush=True), until=a.until)
        print(f"status={state.status} artifacts={folder}")
        if state.error:
            print(f"error.json: {folder / 'error.json'}", file=sys.stderr)
            return 1
        return 0

    blockers = service.readiness(preset)
    if blockers:
        raise SystemExit("Not ready for full generation:\n- " + "\n- ".join(blockers))
    row = db.create(record["id"], preset.model_dump())
    print(f"queued job {row['id']}; run `python -m app.worker` and watch GET /api/jobs/{row['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
