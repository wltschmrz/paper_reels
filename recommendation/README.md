# ScholarShorts · Recommendation

A personalised arXiv recommender in the style of **Scholar Inbox** (Flicke et al., arXiv:2504.08385), built
as the recommendation part of *paper_reels*. Users create an account, add papers they like, rate papers in
a short active-learning survey and then receive a ranked **Daily Digest** and **Weekly Digest** of new
papers, on the web (list or short-form *reels* view) and by e-mail. Reel generation and the paper/reel QA
model are built by other teams and plug into the interfaces described [below](#reels-and-qa-integration).

This folder is self-contained: code, web app, tests, this README, `requirements.txt` and a data snapshot
(`release/`, 726k papers, 70k of them with embeddings, LLM labels and map coordinates).

## Features

- **Collection** of new arXiv papers every weekday, filed under their arXiv posting date; continuous
  backfill of older AI papers (cs.AI/LG/CV/CL/RO, stat.ML, eess.IV, medical imaging, …) while the APIs allow.
- **Per-user model**: GTE-Large embeddings (PCA-256) and a weighted logistic regression trained on the user's
  ratings plus random archive papers; relevance in [-100, 100].
- **Onboarding**: at least 10 liked papers (search-as-you-type), then at least 20 ratings chosen by active
  learning from either *Highly cited* papers or *Recent & relevant* papers. *Update relevance* lets users
  rate more at any time or reset.
- **Views**: Daily Digest, Weekly Digest and Trending, each as a list or as reels (video, summary, QA);
  Scholar Map (t-SNE) with LLM labels (field › subfield › sub-subfield, keywords, key sentence by Qwen3.5-9B);
  authors with ≥ 10k citations are highlighted in green.
- **E-mail** via SMTP (e.g. Gmail): daily digest at 12:00 KST, weekly digest on Mondays at 10:00 KST.

## Quick start

Requirements: Linux or macOS, Python ≥ 3.11, ~3 GB disk. A GPU is optional for serving (embedding new
papers on CPU is slow but works) and recommended for LLM labelling.

```bash
cd recommendation
python -m venv .venv && . .venv/bin/activate
pip install torch                      # pick the build matching your CUDA/CPU first (pytorch.org)
pip install -r requirements.txt

python -m scholar_rec restore-data     # unpacks release/ into data/ (≈1 min, ~3.8 GB)
cp .env.example .env                   # then fill in the SMTP values (see "E-mail")
scripts/run_server.sh                  # http://localhost:8618
```

Open <http://localhost:8618>, create an account and follow the onboarding. Optional demo accounts with
synthetic interests (`demo-<persona>@example.com`, password `demo1234`):
`python -m scholar_rec demo-users`.

The arXiv API needs no key. GTE-Large (0.7 GB) is downloaded from Hugging Face on first use.

## E-mail (Gmail)

1. Use a Google account dedicated to sending (e.g. a new Gmail address) and turn on **2-Step Verification**
   (Google Account → Security).
2. Create an **App password** (Google Account → Security → App passwords) and copy the 16 characters.
3. Put them in `recommendation/.env` (never commit this file; it is git-ignored):

```bash
SR_SMTP_HOST=smtp.gmail.com
SR_SMTP_PORT=587
SR_SMTP_USER=your.sender@gmail.com
SR_SMTP_PASSWORD=abcdefghijklmnop
SR_SMTP_FROM=your.sender@gmail.com
```

Without `SR_SMTP_HOST` e-mails are written to `data/outbox/` and shown on the *Mailbox* page instead.
The default mail layout is a short card list without banners, buttons, images or bulk-mail headers so that
Gmail files it under *Primary* (where the phone app notifies). Recipients should still mark the first mail
as *Not spam* / move it to *Primary* once. Links in mails use `SR_BASE_URL`, which must be reachable from
the recipients' phones (see [Public address](#public-address)).

## Running in production

`scripts/run_server.sh` loads `.env` and starts the server with the in-process scheduler (`SR_SCHEDULER=1`).
The scheduler works in Korean time (KST) and checks every 10 minutes:

| Job | When (KST) | What |
|---|---|---|
| Collection | weekdays from 10:00 | fetch the papers arXiv announced since the last run (retried until the API has them), embed, label, place on the map |
| Daily e-mail | weekdays at 12:00 | digest of the newest posting day, to users whose e-mail weekdays include today |
| Weekly e-mail | Mondays at 10:00 | best papers posted Mon–Sun of the previous week (users can turn it off) |

`scripts/run_grow.sh` keeps adding older AI papers (backfill) in a separate process; it pauses on weekdays
09:30–12:00 so the daily collection gets the arXiv quota first. Logs go to stdout; redirect as needed.

### LLM labelling (optional but recommended)

Labels (field › subfield › sub-subfield, keywords, method, key sentence) come from **Qwen/Qwen3.5-9B** via
vLLM. vLLM pins its own torch, so install it in a separate environment and point the server at it:

```bash
python -m venv .venv_vllm && .venv_vllm/bin/pip install vllm
echo "SR_VLLM_PYTHON=$PWD/.venv_vllm/bin/python" >> .env
```

The worker uses at most the free GPU memory (`SR_VLLM_GPU_MEM`, default 0.35 of the card). Without vLLM it
falls back to `transformers` (much slower); papers without labels are still recommended.

### Public address

Phones must be able to open the links in e-mails. Run the server behind your own domain (reverse proxy,
`SR_BASE_URL=https://your.domain`) or, for testing, a Cloudflare quick tunnel:
`scripts/run_tunnel.sh` (needs `cloudflared` on the PATH). A quick tunnel gets a new random URL on every
start; the script writes it to `data/base_url.txt`, which the server reads for every mail
(`SR_BASE_URL_FILE`).

## Configuration

All settings are environment variables (put them in `.env`). The most relevant ones:

| Variable | Default | Meaning |
|---|---|---|
| `SR_SMTP_HOST`, `SR_SMTP_PORT`, `SR_SMTP_USER`, `SR_SMTP_PASSWORD`, `SR_SMTP_FROM` | – / 587 / – / – / user | mail delivery (empty host → local outbox) |
| `SR_SMTP_FROM_NAME` | ScholarShorts Digest | sender display name |
| `SR_BASE_URL`, `SR_BASE_URL_FILE` | http://localhost:8618 / – | public base URL for links in mails (file wins if set) |
| `SR_SCHEDULER` | 0 (1 in `run_server.sh`) | in-process scheduler |
| `SR_DAILY_HOUR`, `SR_DAILY_MAIL_HOUR`, `SR_WEEKLY_MAIL_HOUR` | 10 / 12 / 10 | collection, daily mail, weekly mail hours (KST) |
| `SR_DATA_DIR` | recommendation/data | database, embeddings, map, outbox |
| `SR_VLLM_PYTHON`, `SR_LLM_MODEL`, `SR_VLLM_GPU_MEM` | – / Qwen/Qwen3.5-9B / 0.35 | LLM labelling |
| `SR_EMBED_MODEL`, `SR_EMBED_DEVICE` | thenlper/gte-large / auto | embeddings |
| `SR_OPENALEX_KEY` | – | OpenAlex key; without it the server IP shares ~1,000 free requests/day (citations, highly cited authors) |
| `SR_OPENREVIEW_USER`, `SR_OPENREVIEW_PASSWORD`, `SR_OPENREVIEW_VENUES` | – / – / ICLR.cc/2027/Conference | OpenReview submissions (skipped without an account) |
| `SR_GROW_CATEGORIES`, `SR_GROW_MAX_PAPERS` | AI categories / 400000 | backfill scope (`""` = all categories) |
| `SR_NOTABLE_MIN_CITATIONS` | 10000 | green "highly cited author" threshold |
| `SR_QA_BACKEND`, `SR_REEL_GENERATOR`, `SR_REEL_TOKEN` | – | integration hooks (below) |
| `SR_QA_URL`, `SR_QA_TOKEN`, `SR_QA_TIMEOUT_SEC` | – / – / 240 | QA model service (`scholar_rec.qa_client`) |
| `SR_SS_URL`, `SR_SS_TOKEN`, `SR_REEL_PRESET`, `SR_REEL_AUTO_PUBLISH` | – / – / reference_quality_ko / 0 | video pipeline (`scholar_rec.reel_generator`) |
| `SR_ADMIN_EMAILS`, `SR_REEL_SYNC_SEC`, `SR_REEL_BATCH_MAX` | – / 60 / 30 | who may start generation, job polling, batch cap |
| `SR_LR_C`, `SR_LR_V`, `SR_LR_S`, `SR_N_RANDOM_NEG` | 0.1 / 0.8 / 5 / 5000 | recommender hyper-parameters |

## Command line

Run from `recommendation/` as `python -m scholar_rec <command>`:

| Command | Purpose |
|---|---|
| `serve [--port 8618]` | web server (use `scripts/run_server.sh` to load `.env`) |
| `restore-data [--force]`, `export-data` | unpack / create the `release/` snapshot |
| `daily [--date YYYY-MM-DD] [--no-email]` | one collection run now |
| `grow [--fetch-only]` | continuous backfill of older AI papers; `--fetch-only` only stores the papers (no GPU), process them later with `embed`, `label`, `citations` |
| `embed`, `label [--all]`, `fit-pca`, `fit-map` | (re)compute embeddings, LLM labels, PCA, t-SNE map |
| `survey-pool`, `citations`, `notable` | top-cited survey pool, OpenAlex citation counts, highly cited authors |
| `collect-archive`, `collect-day` | build an archive from scratch / fetch one day |
| `demo-users`, `simulate` | demo accounts / synthetic-user evaluation |
| `reels import-main \| scan \| add \| list \| sync \| import-jobs \| generate-batch \| requests`, `qa-pending`, `admin` | reel and QA integration |

## Reels and QA integration

**Reels** (`scholar_rec/reels.py`): a reel is a video about one paper. Register it in any of three ways:
`reels.register_reel(paper_id, video, title=…, thumbnail=…, transcript=…)` in Python;
`POST /api/reels` with header `X-Reel-Token: $SR_REEL_TOKEN` and the same fields as JSON; or drop
`data/reels/inbox/<arxiv id>/<name>.mp4` (with optional `.json`, `.jpg`, `.srt`) and run `reels scan` (also
run daily). With `SR_REEL_GENERATOR=package.module:function`, the *Request a reel* button calls
`function(paper) -> {"video": …, …}`. `reels import-main` registers the demo reels of the `main` branch.

**Connected backends** (see `docs/INTEGRATED_SERVICE.md` at the repository root):
`SR_QA_BACKEND=scholar_rec.qa_client:answer` asks the LLaDA2.1-mini paper Q&A service (`backend/qa/server.py`,
`SR_QA_URL`) about any paper, sending its PDF URL, the reel transcript and moment and the earlier turns;
`SR_REEL_GENERATOR=scholar_rec.reel_generator:submit` queues a Claude job on the video pipeline's owner API
(`SR_SS_URL`, `SR_SS_TOKEN`) and registers the reel once the validated video is published. Only admins
(`SR_ADMIN_EMAILS`, or `python -m scholar_rec admin <email>`) start generation; papers with a reel or an active
job are not generated again. `reels sync | import-jobs | generate-batch --file F --yes | requests` manage jobs.

**QA** (`scholar_rec/qa.py`): set `SR_QA_BACKEND=package.module:function`. It is called as
`function(question, context, history)` and returns a string or `{"answer": …, "sources": […]}`. `context`
contains the paper (title, authors, abstract, labels, key sentence, URLs) and, when a reel is selected, its
title and transcript; questions about a moment of the reel add `context["reel"]["moment"]` (time and the
narration around it). Questions asked before a backend is connected are stored and can be answered later
with `qa-pending`.

## Data snapshot (`release/`)

<!-- snapshot:start -->
`release/` holds a snapshot made by `export-data` (see `release/MANIFEST.json` for counts and checksums):
726,312 papers (archive Jun–Nov 2026, AI backfill back to 2014-12-31, digests up to 2026-12-10, 4,680
top-cited survey papers) with metadata and the PCA and t-SNE models. 70,247 of the papers also have 256-d
embeddings and map coordinates and 65,178 have Qwen3.5-9B labels; the rest were collected with
`grow --fetch-only` and become usable after `embed`, `label` and `citations` (the daily run places them on
the map). Files larger than 90 MB are split into numbered parts (`*.000`, `*.001`, …) that `restore-data`
joins again. The snapshot contains **no accounts, ratings, e-mails, sessions or secrets**. The 1024-d raw
embeddings are not included; refitting the PCA (`fit-pca`) therefore requires re-embedding (`embed`) first.
<!-- snapshot:end -->

## Method

| Step | Implementation |
|---|---|
| Representation | GTE-Large on "title [SEP] abstract", PCA to 256-d fitted on the archive |
| User model | logistic regression (C = 0.1) on liked papers (positive), disliked papers and 5,000 random archive papers (negative); the negatives together weigh 5 × the positives, 80 % of that on the disliked papers |
| Relevance | logit mapped piecewise-linearly to [-100, 100] (archive 99.9th percentile → 100, decision boundary → 0) |
| Survey | candidates above, just below and far below the decision boundary (45/40/15 %); *Highly cited* shows a random paper among the 5 % most cited of the chosen group, *Recent & relevant* one of the 15 most relevant papers of the last 30 days (groups 60/30/10 %) |
| Map | openTSNE (cosine, perplexity 30); new papers placed with `transform`; labels at density peaks |
| Labels | Qwen3.5-9B (non-thinking) via vLLM; key sentence kept only if copied verbatim from the abstract |

Offline evaluation with 8 synthetic personas (`simulate`, results in `data/eval/results.json` after a run):
the active-learning survey reaches ROC-AUC 0.972, P@10 0.763 and nDCG@20 0.729 on 7 held-out digest days,
versus 0.958 / 0.698 / 0.660 for a random survey and 0.964 / 0.683 / 0.640 with seed papers only.

## Layout

```
recommendation/
  README.md  requirements.txt  .env.example  scripts/  release/  tests/
  scholar_rec/   api.py (FastAPI)  pipeline.py (daily run, e-mails, scheduler)  collect.py  grow.py
                 embed.py  labels.py  label_worker.py  maps.py  recommender.py  survey.py  notable.py
                 mailer.py  reels.py  qa.py  release.py  simulate.py  db.py  config.py  sources/
  web/           index.html  app.js  reels.js  map.js  style.css  img/
  data/          (created at runtime, git-ignored)
```

Tests: `python -m pytest tests -q`.
