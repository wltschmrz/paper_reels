"""CLI: python -m scholar_rec <command> (run from the `recommendation/` directory)."""
from __future__ import annotations

import argparse
import json
import logging
from datetime import date


def main() -> None:
    ap = argparse.ArgumentParser(prog="scholar_rec")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the SQLite schema")
    sub.add_parser("collect-archive", help="fetch the ~10k-paper arXiv archive")
    c = sub.add_parser("collect-day", help="fetch one digest day's arXiv papers")
    c.add_argument("date")
    sub.add_parser("embed", help="GTE-Large embeddings for papers without one")
    sub.add_parser("fit-pca", help="fit PCA-256 on the archive and rewrite the 256-d matrix")
    lb = sub.add_parser("label", help="LLM field/subfield/keywords/method labels")
    lb.add_argument("--limit", type=int)
    lb.add_argument("--all", action="store_true", help="relabel every paper (e.g. after changing SR_LLM_MODEL)")
    sub.add_parser("fit-map", help="t-SNE Scholar Map of the archive (+ place other papers)")
    d = sub.add_parser("daily", help="run the daily pipeline (fetch, embed, label, map, digests, e-mails)")
    d.add_argument("--date", help="digest day YYYY-MM-DD (default: today KST)")
    d.add_argument("--no-fetch", action="store_true")
    d.add_argument("--no-label", action="store_true")
    d.add_argument("--no-email", action="store_true")
    s = sub.add_parser("serve", help="run the web server")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8618)
    sm = sub.add_parser("simulate", help="synthetic-user evaluation of the recommender")
    sm.add_argument("--repeats", type=int, default=3)
    sub.add_parser("demo-users", help="create demo accounts with synthetic preferences")
    sub.add_parser("survey-pool", help="add top-cited arXiv papers (OpenAlex) as the onboarding survey pool")
    sub.add_parser("citations", help="refresh OpenAlex citation counts of all arXiv papers")
    rp = sub.add_parser("reels", help="reel integration: import demo reels from main, scan the inbox, register one, "
                                      "follow/import video-pipeline jobs, queue generation")
    rp.add_argument("action", choices=["import-main", "scan", "add", "list", "sync", "import-jobs", "generate-batch",
                                       "requests"])
    rp.add_argument("--file", help="generate-batch: text file with one paper ID per line")
    rp.add_argument("--limit", type=int, help="import-jobs / generate-batch: at most this many (default SR_REEL_BATCH_MAX=30)")
    rp.add_argument("--yes", action="store_true", help="generate-batch: confirm paid generation (Claude API)")
    rp.add_argument("--paper"); rp.add_argument("--video"); rp.add_argument("--title"); rp.add_argument("--thumbnail")
    rp.add_argument("--transcript", help="text or .srt file"); rp.add_argument("--style"); rp.add_argument("--lang")
    gp = sub.add_parser("grow", help="keep adding older arXiv papers (embed, label, map, citations) while the APIs allow")
    gp.add_argument("--batch", type=int, default=5000)
    gp.add_argument("--max-papers", type=int, default=None)
    gp.add_argument("--fetch-only", action="store_true", help="only fetch and store papers (no embedding/labels/map/citations)")
    nb = sub.add_parser("notable", help="mark highly cited authors (OpenAlex) on recent / shown papers")
    nb.add_argument("--days", type=int, default=10)
    ex = sub.add_parser("export-data", help="write a shareable data snapshot (no accounts/secrets) to release/")
    ex.add_argument("--out", default=None)
    rs = sub.add_parser("restore-data", help="rebuild data/ from the snapshot in release/")
    rs.add_argument("--src", default=None)
    rs.add_argument("--force", action="store_true", help="overwrite an existing database")
    sub.add_parser("qa-pending", help="answer stored questions with the connected QA backend (SR_QA_BACKEND)")
    ad = sub.add_parser("admin", help="grant or revoke the right to start reel generation")
    ad.add_argument("email")
    ad.add_argument("--revoke", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from . import db
    db.init()
    if a.cmd == "init":
        return
    if a.cmd == "collect-archive":
        from . import collect
        print(collect.collect_archive())
    elif a.cmd == "collect-day":
        from . import collect
        print(collect.collect_digest_day(date.fromisoformat(a.date)))
    elif a.cmd == "embed":
        from . import embed
        print(embed.embed_missing())
    elif a.cmd == "fit-pca":
        from . import embed
        embed.fit_pca()
    elif a.cmd == "label":
        from . import labels
        from . import maps
        print(labels.label_missing(limit=a.limit, relabel_all=a.all))
        maps.invalidate()
        maps.payload()
    elif a.cmd == "fit-map":
        from . import maps
        maps.fit()
        maps.invalidate()
        maps.payload()
    elif a.cmd == "daily":
        from . import pipeline
        res = pipeline.run_daily(date.fromisoformat(a.date) if a.date else None, fetch=not a.no_fetch,
                                 label=not a.no_label, notify=not a.no_email)
        print(json.dumps(res, indent=1))
    elif a.cmd == "serve":
        import uvicorn
        uvicorn.run("scholar_rec.api:app", host=a.host, port=a.port, log_level="info")
    elif a.cmd == "simulate":
        from . import simulate
        simulate.run(repeats=a.repeats)
    elif a.cmd == "demo-users":
        from . import simulate
        simulate.create_demo_users()
    elif a.cmd == "survey-pool":
        from . import survey
        survey.build_pool()
        survey.update_citations()
    elif a.cmd == "citations":
        from . import survey
        survey.update_citations()
    elif a.cmd == "reels":
        from . import reels
        if a.action == "import-main":
            print(reels.import_main_branch(), "reels imported from origin/main")
        elif a.action == "scan":
            print(reels.scan_inbox(), "reels registered from", reels.config.REELS_DIR / "inbox")
        elif a.action == "add":
            import os
            tr = open(a.transcript).read() if a.transcript and os.path.exists(a.transcript) else a.transcript
            print(reels.register_reel(a.paper, a.video, title=a.title, thumbnail=a.thumbnail, transcript=tr,
                                      style=a.style, lang=a.lang, source="cli"))
        elif a.action == "sync":
            print(json.dumps(reels.sync_generation()))
        elif a.action == "import-jobs":
            print(json.dumps(reels.import_jobs(a.limit), indent=1))
        elif a.action == "generate-batch":
            if not a.file:
                ap.error("generate-batch needs --file")
            ids = [l.split("#")[0].strip() for l in open(a.file) if l.split("#")[0].strip()]
            if not a.yes:
                ap.error(f"{len(ids)} papers: generation calls the paid Claude API; add --yes to confirm")
            admin = {"id": None, "email": "cli", "is_admin": 1}
            for row in reels.generate_batch(ids, admin, a.limit):
                print(json.dumps(row, ensure_ascii=False))
        elif a.action == "requests":
            for r in db.get().execute("SELECT paper_id, status, stage, progress, job_id, error, updated_at FROM reel_requests "
                                      "ORDER BY updated_at DESC"):
                print(*[x if x is not None else "" for x in r], sep="\t")
        else:
            for r in db.get().execute("SELECT id, paper_id, title, video_url FROM reels ORDER BY created_at"):
                print(*r, sep="\t")
    elif a.cmd == "grow":
        from . import grow
        grow.run(batch=a.batch, max_papers=a.max_papers, fetch_only=a.fetch_only)
    elif a.cmd == "notable":
        from . import notable
        print(notable.update(notable.priority_ids(a.days)))
    elif a.cmd in ("export-data", "restore-data"):
        from pathlib import Path
        from . import release
        rel = Path(__file__).resolve().parent.parent / "release"
        if a.cmd == "export-data":
            print(release.export_snapshot(Path(a.out) if a.out else rel))
        else:
            print(release.restore_snapshot(Path(a.src) if a.src else rel, force=a.force))
    elif a.cmd == "admin":
        with db.tx() as c:
            n = c.execute("UPDATE users SET is_admin=? WHERE lower(email)=lower(?)", (0 if a.revoke else 1, a.email)).rowcount
        print(f"{a.email}: {'revoked' if a.revoke else 'admin'}" if n else f"no user {a.email}")
    elif a.cmd == "qa-pending":
        from . import qa
        print(qa.answer_pending(), "questions answered")


if __name__ == "__main__":
    main()
