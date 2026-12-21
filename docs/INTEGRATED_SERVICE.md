# 통합 서비스: 추천 + 영상(Shorts) + 논문 QA

사용자는 **하나의 웹사이트**(recommendation 서버)에서 논문 추천을 받고, 영상을 보고, 논문과 영상에 대해 질문한다.
영상 생성과 QA 모델은 각각 별도 프로세스로 실행하고, recommendation 서버가 내부 HTTP로 호출한다.
설계 배경은 [INTEGRATION_PLAN.md](INTEGRATION_PLAN.md)에 있다.

```
브라우저 ──> recommendation 서버 :8618  (공개. 웹 + /api + /media/reels)
               ├──> QA 모델 서버 :8100      backend/qa/server.py   (GPU, 127.0.0.1 / SSH 터널)
               └──> owner API :8000         backend/app/api.py     (127.0.0.1)
                      └── worker            backend/app/worker.py  (Claude API + Docker Manim sandbox + TTS/ASR + FFmpeg)
```

| 서비스 | 디렉터리 | Python 환경 | 공개 여부 |
|---|---|---|---|
| recommendation (웹, 추천, 영상 피드, QA 기록) | `recommendation/` | `recommendation/.venv` ← `recommendation/requirements.txt` | 공개 (8618) |
| owner API + 영상 생성 worker | `backend/` | `.venv` ← `backend/requirements.txt` | 내부 전용 |
| QA 모델 서버 (LLaDA2.1-mini) | `backend/qa/` | 별도 GPU 환경 `ENV` (torch 2.8, transformers 5.1, pymupdf) | 내부 전용 |
| 논문 labeling (Qwen3.5-9B, 선택) | `recommendation/scholar_rec/label_worker.py` | `recommendation/.venv_vllm` | – |

> 논문 labeling용 Qwen과 QA용 LLaDA는 그대로 둔다. 영상 생성의 LLM 단계 5개(understand, storyboard, visual_code,
> visual_qa, judge)는 모두 Claude로 실행한다. local Qwen 서버(`SS_QWEN_BASE_URL`)는 필요 없다.

## 1. 설치

### recommendation (웹 서버)
```bash
cd recommendation
python -m venv .venv && . .venv/bin/activate
pip install torch            # 새 논문 임베딩에 필요(CPU 가능). 서빙만 할 때는 생략해도 기존 추천은 동작한다.
pip install -r requirements.txt
python -m scholar_rec restore-data    # release/ → data/ (처음 한 번. 이미 data/가 있으면 덮어쓰지 않는다)
cp .env.example .env                  # 아래 3절 참고
```

### owner API + worker (영상 생성)
`docs/BACKEND.md`의 "연구실 Ubuntu 데스크탑 설치 순서"를 따른다. 필요한 것: FFmpeg, LaTeX, Manim, 로컬 TTS/ASR 모델, Docker 렌더 이미지.
```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
SS_MODELS_DIR="$PWD/backend/models" bash backend/tools/fetch_models.sh
docker build -f backend/tools/Dockerfile.render -t scholarshorts-render:local backend
cp backend/.env.example backend/.env     # ANTHROPIC_API_KEY, SS_ANTHROPIC_MODEL, SS_ANTHROPIC_REVIEW_MODEL, SS_API_TOKEN
```

### QA 모델 서버 (GPU 서버)
```bash
uv venv -p 3.11 ENV
uv pip install --python ENV/bin/python torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
uv pip install --python ENV/bin/python transformers==5.1.0 accelerate safetensors pymupdf fastapi "uvicorn[standard]" httpx
```
모델 가중치(LLaDA2.1-mini)는 GPU 서버에 미리 받아 둔다. 논문 PDF는 첫 질문 때 arXiv/OpenReview에서 받아 `SS_QA_PAPERS`에 캐시한다.

## 2. 실행 (터미널 4개)

```bash
# (1) QA 모델 서버 — GPU 서버에서, GPU 예약 시간 안에만
SS_QA_MODEL=/path/to/LLaDA2.1-mini SS_QA_TOKEN=<공유 비밀> PYTHONPATH=backend \
  ENV/bin/python -m uvicorn qa.server:app --host 127.0.0.1 --port 8100
#     웹 서버가 다른 기계라면:  ssh -N -L 8100:127.0.0.1:8100 <gpu-server>

# (2) owner API (내부 전용)
cd backend && ../.venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 8000

# (3) 영상 생성 worker (Docker가 되는 기계)
cd backend && ../.venv/bin/python -m app.worker

# (4) 공개 웹 서버
cd recommendation && scripts/run_server.sh          # http://<host>:8618
```

(2)~(4)는 한 번에 실행할 수도 있다. QA 서버로 가는 SSH 터널도 함께 연다. Ctrl+C로 모두 멈춘다. 로그는 `logs/`에 남는다.
```bash
QA_SSH="-p <ssh 포트> <user>@<gpu-server>" scripts/serve_all.sh
```

QA가 GPU를 쓰는지 확인: `curl http://127.0.0.1:8100/health`의 `gpu.weights_on`에 `0`, `1` 같은 GPU 번호가 나오고
`gpu.devices[].allocated_gb`가 0보다 크면 모델이 GPU에 올라가 있다. LLaDA 로더는 층 하나라도 CPU에 놓이면 시작을 거부한다.
질문하는 동안 GPU 서버에서 `watch -n1 nvidia-smi`로 사용률이 오르는지 본다.

관리자 지정: `.env`에 `SR_ADMIN_EMAILS=you@lab.org`를 넣거나, 가입한 계정에 `python -m scholar_rec admin you@lab.org`를 실행한다.

## 3. 환경변수

recommendation (`recommendation/.env`, 예시 `recommendation/.env.example`):

| 변수 | 의미 |
|---|---|
| `SR_QA_BACKEND=scholar_rec.qa_client:answer` | QA 연결. 비우면 질문을 저장만 한다. |
| `SR_QA_URL`, `SR_QA_TOKEN`, `SR_QA_TIMEOUT_SEC` | QA 서버 주소, `SS_QA_TOKEN`과 같은 값, 응답 대기 시간(기본 240초) |
| `SR_REEL_GENERATOR=scholar_rec.reel_generator:submit` | 영상 생성 연결. 비우면 요청을 저장만 한다. |
| `SR_SS_URL`, `SR_SS_TOKEN` | owner API 주소, `backend/.env`의 `SS_API_TOKEN`과 같은 값 |
| `SR_REEL_PRESET` | 생성 preset (기본 `reference_quality_ko`). `reference_quality_ko_sonnet`은 5단계 모두 Sonnet이다. |
| `SR_REEL_PROVIDERS` | preset의 LLM 단계에 허용할 provider (기본 `anthropic`). local Qwen 배치는 `anthropic,qwen` + `SR_REEL_PRESET=qwen_reference_ko`. |
| `SR_REEL_AUTO_PUBLISH` | 1이면 검증을 통과한 job을 자동 게시한다. 0(기본)이면 owner가 운영 콘솔에서 검토한 뒤 게시한다. |
| `SR_REEL_SYNC_SEC`, `SR_REEL_BATCH_MAX` | job 상태 확인 주기(60초), 일괄 처리 상한(30) |
| `SR_ADMIN_EMAILS` | 유료 생성을 시작할 수 있는 계정 |

owner API (`backend/.env`):
- Claude: `ANTHROPIC_API_KEY`, `SS_ANTHROPIC_MODEL`(이해·대본·코드), `SS_ANTHROPIC_REVIEW_MODEL`(visual_qa·judge)
- `SS_ANTHROPIC_THINKING_HEADROOM`(기본 32000): Opus 5.5·Sonnet 5.5는 항상 사고(thinking)하고 그 토큰이 출력 한도에 포함된다. 단계별 출력 한도에 이 값을 더한다. 생성된 토큰만 과금되므로 한도를 올려도 비용은 늘지 않는다. 2026-12-14 시험에서 understand 단계가 8000 한도에 잘려 추가했다.
- 실측 비용(2026-12-14, 2505.13447, `reference_quality_ko`: Opus 3단계 + Sonnet 검토): 약 $3.07, 21분, 검증 14/14 통과.
- 실측(2026-12-14, `reference_quality_ko_sonnet`, 10편): 합계 $14.26, 편당 $1.11–1.75, 약 15분. 14/14 통과는 1편, 나머지는 주로 claims_judged 실패.
- local Qwen(2026-12-14, frodo 3090 ×2): Qwen3-VL-32B-FP8은 2장에서 context가 약 27k라 논문을 다 못 읽는다. Qwen3-VL-30B-A3B-FP8을 TP2, 98k context로 띄웠다. 8편 편당 약 11분, 1편은 storyboard 재시도 후 성공. 7편 모두 layout_qa 실패.
- `SS_SCENE_WORKERS`(기본 4): 장면 코드 작성·미리보기 검사·수정을 동시에 처리할 장면 수. `SS_RENDER_WORKERS`(기본 3): 동시에 돌릴 sandbox 렌더(각 CPU 2개, 메모리 3GB). 2026-12-17 DDPM(Sonnet) 측정: 장면 단계 12.5분 → 약 3분, 한 편 9.5분, $1.26.
- 그 밖: `SS_API_TOKEN`, `SS_JOB_TIMEOUT_SEC`
- QA 서버 변수(`SS_QA_*`)는 `backend/.env.example`에 정리되어 있다.

## 4. 동작

### QA
- 사용자가 영상을 보다가 질문하면 recommendation이 다음을 QA 서버로 보낸다: 논문 ID, PDF URL, 영상 제목, transcript, 멈춘 시점(m:ss)과 그 앞뒤 내레이션, 최근 대화 3턴.
- QA 서버는 논문 전체를 읽는다. 같은 논문의 후속 질문은 KV cache를 재사용한다. 숫자와 절 번호를 논문과 대조하고, 틀리면 한 번 다시 생성한다. 남은 오류 문장은 지운다.
- 영상 문맥은 논문 뒤에 붙인다. 그래서 논문 cache는 영향받지 않고, 근거는 언제나 논문이다.
- 실패하면 질문을 저장하고 이유를 화면에 보여준다. 이유는 서버 연결 실패, timeout, PDF 다운로드 실패, PDF 형식 오류, 모델 미준비로 구분된다. 저장된 질문은 `python -m scholar_rec qa-pending`으로 다시 답한다.

### 영상 생성
| 상태 (`reel_requests.status`) | 뜻 |
|---|---|
| `requested` | 저장만 됨. 생성기가 없거나 일반 사용자의 요청이다. |
| `pending` → `running` | owner API job queue에 들어갔다 → worker가 생성 중이다 (`stage`, `progress`). |
| `review` | 검증까지 끝났고 owner의 게시를 기다린다. |
| `done` | 게시된 영상을 받아 `reels`에 등록했다. Shorts 피드에 나온다. |
| `failed` | 생성 실패, 검증 실패, 준비 미비(예: API 키 없음). `error`에 이유가 있다. |

- 게시된(검증 통과) job만 등록한다. 실패했거나 검증되지 않은 영상은 사용자에게 보이지 않는다.
- 예외: owner가 영상을 보고 `POST /api/jobs/{id}/publish`에 `{"override": true, "note": "<이유>"}`를 보내면 점검에 실패한 영상도 게시된다. 메모가 없으면 422, 점검 보고서가 불완전하면 409. 게시본에는 `validation: owner_override`, `failedChecks`, `reviewNote`가 남는다.
- 영상이 없는 논문에는 "No reel yet"만 표시한다. 가짜 영상으로 채우지 않는다.
- 이미 영상이 있거나 생성 중인 논문은 다시 생성하지 않는다.
- 생성은 웹 서버를 막지 않는다. 요청 처리는 job 등록까지만 하고, 상태 확인은 백그라운드 스레드가 맡는다.

### 사전 생성 영상 일괄 등록 (시연용, 최대 30개)
```bash
cd recommendation
python -m scholar_rec reels import-jobs            # owner API에 게시된 영상을 모두 등록 (멱등)
python -m scholar_rec reels scan                   # data/reels/inbox/<arxiv id>/<name>.mp4 (+ .json/.jpg/.srt)
python -m scholar_rec reels generate-batch --file papers.txt --yes   # 유료: 최대 30편을 생성 큐에 넣는다
python -m scholar_rec reels requests               # 요청과 job 상태
python -m scholar_rec reels sync                   # 상태를 지금 한 번 동기화
```
`generate-batch`는 영상이 있거나 진행 중인 논문을 건너뛴다. `--yes` 없이는 실행되지 않는다.

## 5. 공개 배포 점검

- 공개 포트는 recommendation 8618 하나다. owner API(8000)와 QA(8100)는 127.0.0.1에 묶고, 다른 기계라면 SSH 터널을 쓴다.
- 브라우저는 세션 쿠키로 recommendation `/api/*`만 호출한다. 다음 값은 서버 `.env`에만 있고 응답이나 JS에 포함되지 않는다.
  - `SR_SS_TOKEN`, `SR_QA_TOKEN`
  - `ANTHROPIC_API_KEY`
  - 내부 서버 주소
- 영상 파일은 recommendation이 복사해 `/media/reels/`로 제공한다(HTTP Range 지원). owner API를 공개할 필요가 없다.
- 유료 생성은 `SR_ADMIN_EMAILS` 또는 `users.is_admin` 계정만 시작할 수 있다. job 목록 API(`/api/reels/requests`)도 관리자 전용이다.
- 리버스 프록시 뒤에서는 `SR_BASE_URL`을 공개 주소로 맞춘다. 첫 질문은 최대 수 분이 걸릴 수 있으므로 프록시 read timeout을 300초 이상으로 둔다.

## 6. DB

- 사용자, 논문, 추천, 게시된 영상(`reels`), QA 기록(`qa_messages`)의 기준은 `recommendation/data/scholar_rec.sqlite3`다.
- 영상 job DB(`backend/data/scholarshorts.sqlite`)는 생성 작업 관리용으로 따로 둔다.
- 스키마 변경은 `db.init()`의 `ALTER TABLE … ADD COLUMN`만 쓴다: `users.is_admin`, `reel_requests.job_id/stage/progress/requested_by/backend_paper_id/preset_id`. 기존 행은 그대로 유지된다(`tests/test_pipeline_integration.py::test_migration_keeps_existing_rows`).
- 논문 ID 매핑은 `recommendation/scholar_rec/paper_ids.py`가 맡는다.
  - recommendation `arxiv:2610.20674` ↔ pipeline·QA `2610.20674`
  - 다른 출처는 PDF 업로드 ID `pdf-…`, QA 키는 `openreview-…`
