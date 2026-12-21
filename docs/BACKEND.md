# 백엔드 설정과 실제 생성 연결

## 현재 실행 상태

- frontend: `http://localhost:5173`
- owner API: 컨테이너 내부 `http://127.0.0.1:8000`; 문서 `/docs`
- frontend `/api`는 Vite 개발 프록시를 통해 API로 연결한다. 별도로 8000을 Windows에 공개할 필요는 없다.
- SQLite 작업 큐 + 별도 Python worker. 서버를 껐다 켜도 job·preset·공개 결과·신고가 보존된다.
- 현재는 **본인 한 명의 개발용 owner workspace**다. 서버에 등록한 본인의 GPT/Claude 키로 결제된다. 타인별 키 저장·계정별 권한·멀티테넌트 BYOK는 아직 구현하지 않았다.
- API 키 2개는 비어 있으며 실제 LLM 호출을 수행하지 않았다. Docker renderer가 없으면 실제 생성 요청은 409로 거절한다. 버튼이 20초 데모로 몰래 대체되지는 않는다.

## 1. API 키를 어디서 발급하나

### OpenAI (GPT)

1. [OpenAI API dashboard의 API keys](https://platform.openai.com/api-keys)에서 프로젝트 키를 생성한다.
2. 해당 API 프로젝트의 결제·사용 한도와 사용할 모델에 대한 접근을 확인한다.
3. `backend/.env`의 `OPENAI_API_KEY=` 뒤에 키를 넣는다.

SDK는 서버 환경변수의 키를 사용한다. [공식 OpenAI quickstart](https://developers.openai.com/api/docs/quickstart).

### Anthropic (Claude)

1. [Claude Console](https://platform.claude.com/) 로그인 → Settings → API keys → Create key.
2. 개인 개발용 키 또는 해당 workspace에 제한된 키를 생성한다. Console의 API 사용 비용과 한도를 확인한다.
3. `backend/.env`의 `ANTHROPIC_API_KEY=` 뒤에 키를 넣는다.
4. 계정 키가 명시적 workspace ID를 요구하면 `ANTHROPIC_WORKSPACE_ID=`도 채운다.

[Claude 공식 키 생성 안내](https://platform.claude.com/docs/en/get-api-key), [Messages API](https://platform.claude.com/docs/en/api/messages/create).

**채팅에 키를 붙이지 않는다. `src/`, `VITE_*`, GitHub 커밋에 넣지 않는다.** 일반 앱 구독 로그인 대신 각 API 콘솔에서 생성한 키를 사용한다.

## 2. 등록 파일

이미 이 작업 환경에는 빈 키와 임의의 로컬 접근 토큰을 가진 `backend/.env`를 만들어 두었다. 이 파일은 gitignore 대상이다. 다른 컴퓨터에서는:

```bash
cp backend/.env.example backend/.env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

생성한 값을 `SS_API_TOKEN`에 넣고 다음을 편집한다:

```dotenv
OPENAI_API_KEY=발급한_OpenAI_키
ANTHROPIC_API_KEY=발급한_Claude_키
SS_API_TOKEN=임의의_긴_로컬_접근_토큰
SS_OPENAI_MODEL=gpt-6-astra
SS_ANTHROPIC_MODEL=claude-opus-5-5
SS_ANTHROPIC_REVIEW_MODEL=claude-sonnet-5-5
```

모델명은 출발 설정이며 실제 비교 평가로 선정한 최적 조합이 아니다. 계정에서 사용 가능한 ID로 변경한다. 서버에 설정한 모델만 UI에서 선택할 수 있다. API 키/모델을 변경한 후 API, worker, Vite를 재시작한다. `SS_API_TOKEN`은 개발 프록시에서만 사용하고 JS 번들에 넣지 않는다.

Vite 개발 서버는 신뢰하는 로컬 네트워크에서만 사용한다. 이 owner proxy를 공개 서비스의 인증으로 재사용하지 않는다. GitHub Pages에는 이 프록시가 없으므로 정적 샘플 영상·데모는 동작하지만 실제 생성에는 별도 인증된 backend deployment가 필요하다.

## 3. 설치와 실행

기본 API만 실행할 때:

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements-api.txt
cd backend
../.venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 8000
```

다른 터미널에서:

```bash
cd backend
../.venv/bin/python -m app.worker
```

frontend는 레포 루트에서 `npm run dev`. Windows 포트 5173 전달 방법은 루트 README 참고. Python/ffmpeg 명령은 현재 Linux 컨테이너 안에서 실행한다.

생성 전체를 실행하려면 worker 환경에 FFmpeg, LaTeX, Manim, 로컬 TTS/ASR와 모델이 필요하다:

```bash
apt-get update
apt-get install -y ffmpeg texlive-latex-base texlive-latex-extra texlive-fonts-recommended dvisvgm libpango1.0-dev libcairo2-dev pkg-config fonts-noto-cjk build-essential
.venv/bin/pip install -r backend/requirements.txt
SS_MODELS_DIR="$PWD/backend/models" bash backend/tools/fetch_models.sh
```

이 작업 환경에는 위 도구와 모델을 설치했다. 모델 다운로드 파일은 git에 포함하지 않는다.

## 4. 생성 Python 코드 격리

API 키를 가진 trusted worker와 LLM이 작성한 Manim 실행 환경을 분리했다. 생성 장면은 Docker에서:

- 네트워크 없음, API 키 없음
- read-only root, 모든 Linux capability 제거, no-new-privileges
- CPU 2, RAM 3GB, PID 128, 장면당 timeout 900초
- job 입력 read-only, job의 `render/`만 쓰기 허용, 임시 파일은 제한된 `/tmp`

```bash
# Docker daemon을 사용할 수 있는 환경에서, 레포 루트 기준
# backend/.dockerignore로 .env와 runtime 데이터가 image에 포함되지 않는다.
docker build -f backend/tools/Dockerfile.render -t scholarshorts-render:local backend
```

**현재 컨테이너에는 Docker CLI/daemon이 없어 이미지 빌드와 격리 경로는 미실행이다.** 가장 단순한 개발 배치는 Docker를 사용할 수 있는 WSL/Linux에서 API와 worker를 실행하는 것이다. worker 자체를 컨테이너로 옮길 경우 daemon이 보는 bind mount의 job 경로가 worker의 절대 경로와 같아야 한다. 단순히 Docker socket을 아무 컨테이너에 연결하는 설정은 제공하지 않았다.

기존 `backend/tools/Dockerfile`은 원본 재현용 레퍼런스 이미지다. 새 API 생성의 보안 경계는 별도 `Dockerfile.render`와 `pipeline/sandbox.py`다. AST lint를 sandbox라고 간주하지 않는다.

## 5. 키 등록 직후 우선 실행할 M1

다음은 실제 API 비용이 발생하는 **명시적 수동 명령**이다. 아직 실행하지 않았다.

```bash
cd backend
PYTHONPATH=. ../.venv/bin/python -m tools.smoke_llm --provider anthropic --preset geometric_intuition_ko
PYTHONPATH=. ../.venv/bin/python -m tools.smoke_llm --provider openai --preset equation_first_ko
```

`understand → storyboard`만 실행하고 생성 코드를 실행하지 않는다. `backend/data/smoke/<id>/job.json`의 실제 input/output token을 확인한다. API key가 없는 상태에서는 호출 전에 중단한다. JSON 계약·인용·필수 섹션·길이·숫자 게이트를 최대 3회 내 통과하는지 먼저 검증해야 한다. 나머지 critical_review_en 프리셋도 같은 방식으로 비교한다.

현재 원문 프롬프트에는 PDF 페이지 본문과 필요한 LaTeX sections를 사용한다. 대형 TikZ 좌표 파일과 스타일 매크로는 프롬프트에서 제외한다. 큰 논문은 길이를 조용히 잘라 보내지 않고 chunked extraction 필요 오류를 낸다. 원본 PaperDoc에는 페이지 텍스트와 LaTeX 원문을 보존한다. 개별 equations/tables 배열에 대한 완전한 LaTeX semantic parser는 후속 개선이다.

## 6. 웹에서 실제 생성

논문 → Generate Short → **Real generation · my API keys**:

- P0: 설명 관점, 필수 섹션, 수식 깊이, 대상 수준, 길이.
- P1: understand / storyboard / visual_code / visual_qa / judge 단계별 GPT·Claude 선택.
- 키·모델·로컬 음성 모델·Docker renderer가 준비되지 않으면 생성을 차단한다.
- 제출하면 SQLite queue에 들어간다. 상단 시계 → Server generation jobs에서 progress·실제 사용 토큰·실패·취소·재시도 확인.
- 성공한 렌더도 먼저 `needs_review`로 보관한다. 영상·검증 JSON을 확인한 뒤 Publish.
- 필수 검증 실패, skip 또는 누락 상태의 결과는 Publish API가 거절한다.
- 게시되면 서버의 Short manifest를 frontend 피드에 추가한다.

가격표는 `backend/pricing.example.json` 형식으로 `backend/pricing.json`에 작성한다. 실제 가격을 확인하기 전에는 비용 미확정으로 표시한다. 레퍼런스 UsageRecord의 `est_cost_usd=0`은 가격표 부재 시 무료라는 뜻이 아니다. UI는 이 값을 청구액으로 표시하지 않고 실제 토큰과 pricing 구성 상태를 보여준다.

## 7. 코드 위치

| 역할                                         | 파일                                                           |
| -------------------------------------------- | -------------------------------------------------------------- |
| HTTP API / owner auth                        | `backend/app/api.py`                                           |
| SQLite queue / 영속 상태                     | `backend/app/db.py`                                            |
| worker / child process / 취소·timeout        | `backend/app/worker.py`, `run_job.py`                          |
| 키·모델·경로                                 | `backend/app/settings.py`, `.env`                              |
| 원문 수집 / PDF·LaTeX / quote gate           | `backend/pipeline/stages/ingest.py`                            |
| 단계 순서 / 공유 facts cache / usage / retry | `backend/pipeline/runner.py`                                   |
| GPT Responses / Claude Messages              | `backend/pipeline/providers/llm_openai.py`, `llm_anthropic.py` |
| 격리 렌더                                    | `backend/pipeline/sandbox.py`                                  |
| 고정 contracts/render kit / golden           | ZIP에서 가져온 `backend/pipeline`, `backend/golden`            |
| 웹 API adapter / 실제 생성 설정              | `src/lib/backend.ts`, `src/components/Studio.tsx`              |
| 서버 작업 UI                                 | `src/components/BackendJobs.tsx`                               |

공유 facts 캐시는 pinned paper version + 전체 source hash + understand model/params + extractor revision으로 분리하고 파일 잠금으로 중복 계산을 막는다. 내용이 같은 소스·모델의 다음 job은 캐시를 쓴다. 취소 전 이미 호출된 API 비용은 되돌리지 않는다.

## 8. API 계약

- `GET /api/config`: 키 유무 boolean, 설정된 모델, 미준비 의존성. 키 자체는 반환하지 않음.
- `GET/POST /api/presets`
- `POST /api/papers/{id}/shorts`: 전체 preset snapshot → 202 job
- `GET /api/jobs`, `GET /api/jobs/{id}`
- `POST /api/jobs/{id}/cancel`, `/retry`, `/publish`
- `GET /api/jobs/{id}/validation`, `/preview/short.mp4`
- `GET /api/shorts`, `/api/media/{id}/short.mp4`
- `POST /api/shorts/{id}/flags`: timestamp, kind, comment → line/claim/source 매핑

신고 API는 이 backend가 생성한 timeline이 있는 게시물에 적용한다. 제공 MP4에는 실제 timeline 파일이 없으므로 임의의 타임스탬프 근거를 만들어 붙이지 않았다. 기존 프론트의 댓글·좋아요는 여전히 localStorage이며 서버 신고 UI 연결은 후속 작업이다.

## 9. 초기 확인 범위 (API 키 등록 전 기록)

`docs/VALIDATION.md`에 이 세션의 실행 결과와 미검증 범위를 기록한다. 원본 reference 문서의 84.1~84.2초와 이번 제공 MP4의 83.6초를 구분한다. API 키가 없어 LLM stage·실측 API 비용·혼합 공급자 전체 생성·모델 품질 비교는 검증하지 않았다. Docker build도 미실행이다. 이 한계를 숨기지 않고 개발 서버에서 상태로 보여준다.

## 원본 영상 품질 재현 방향 (2026-10-18)

두 Drifting baseline은 고정된 여섯 장면을 공유했기 때문에 영상 구성이 비슷하다. 같은 프롬프트가 다른 모델에서 같은 대본/영상을 보장하는 것은 아니다. 동일 모델도 추론 설정과 샘플링에 따라 달라질 수 있다.

`backend/presets/reference_quality_ko.json`은 원본 Flow Map 설정을 기반으로 60초, 문제/방법/결과/한계, 수식 깊이 2, 기하적 설명을 설정한다. 분석·대본·시각화 코드는 Opus, 검토는 Sonnet 구성이다. 비용이 더 들 수 있으므로 이 프리셋으로 이번에는 유료 실행하지 않았다.

실제 storyboard 프롬프트에 원본의 장면별 시각 설계를 참고 자료로 연결했다. 원본의 논문 주장/수치를 복사하지 않고, 장면마다 시작→변화→결론을 설계하도록 한다. 코드 생성에는 늘 같은 S4를 넣던 것에서 해당 visual type에 맞는 golden 장면을 선택하도록 바꿨다. 기존 음성 동기화·Manim·미리보기 검토·수정 루프는 유지한다.

이 개선은 프롬프트/구조 검증까지 완료했으며, 새로운 논문으로 원본 품질을 재현한 영상 검증은 아직 아니다. 생성 코드의 실행에 필요한 Docker가 현재 개발 컨테이너에 없다. Docker가 가능한 독립 worker 환경에서 `docker build -f backend/tools/Dockerfile.render -t scholarshorts-render:local backend`로 렌더 이미지를 준비하고 API의 readiness가 통과한 뒤 실행해야 한다. Docker CLI만 설치하는 것으로는 충분하지 않고 daemon 접근·bind mount 경로도 일치해야 한다. 격리를 우회해 생성 코드를 로컬로 실행하지 않는다.

## Reference v2 / Windows Docker Desktop bridge

`reference/PIPELINE (2).md`와 `scholarshorts-pipeline (2).zip`의 품질·토큰 효율 개선을 함께 통합했다. narrative.arc, tension facts, visual.moving/reuse_frame_from, 서사 예제, 시각화 종류별 helper 포함 예제, 압축 JSON/스키마, 고정/스타일/예제/데이터/작업 프롬프트 블록을 사용한다. Claude는 최대 4개의 명시적 cache breakpoint를 사용하며 일회성 코드 예제는 캐시하지 않는다. GPT는 안정된 prefix와 자동 캐시를 사용한다. 두 공급자 모두 일반 입력·캐시 읽기·캐시 쓰기·출력 usage를 분리한다. 공급자 오류 자동 재시도를 끄고, 잘린 응답도 사용량을 저장한 후 멈춘다.

레이아웃/overrun 결정론 검사에 실패하면 유료 비전 검토를 생략하며, 비전 입력은 대표 3패널 이하(각 270×480)로 줄인다. 원본 fixture의 scene 코드는 변경하지 않는다. 기존 파일 경로/scene ID 검사, 키 보호, PDF 수집, 근거 캐시 잠금, 실패 검증 게시 차단은 보존했다. ZIP의 mock provider를 실제 생성 경로에 넣지 않았다.

Windows PowerShell에서:

```powershell
docker cp cuda13-dev:/workspace/mvp/paper_reels/backend/tools/connect-renderer.ps1 "$env:TEMP\scholarshorts-renderer.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\scholarshorts-renderer.ps1"
```

이 스크립트는 Docker 소켓/daemon을 외부에 공개하거나 개발 컨테이너를 재생성하지 않는다. 전용 렌더 이미지를 빌드한 뒤 파일 큐를 읽는다. 장면·음성·스토리보드·신뢰된 render kit만 복사하고, API 키는 전달하지 않는다. 렌더 컨테이너는 network=none, readonly root, non-root UID, cap-drop ALL, no-new-privileges, CPU 2 / memory 3GB / pids 128 / 900초 제한을 사용한다. PowerShell 창을 유지해야 하며 Ctrl+C로 중단한다. 최초 이미지 빌드 완료 전 유료 실행을 시작하지 않는다. 개발 API의 기존 Docker readiness는 자동 변경하지 않으며 현재 bridge는 수동 비교 CLI용이다.

연결 후 컨테이너에서:

```bash
PYTHONPATH=backend .venv/bin/python backend/tools/run_reference_comparison.py --provider openai
PYTHONPATH=backend .venv/bin/python backend/tools/run_reference_comparison.py --provider anthropic
```

Flow Map 논문의 동일한 제공 근거 목록을 재사용하고 대본부터 새로 생성한다. GPT‑5.4 (medium), Claude Opus 5.5 (검토 Sonnet 5.5), 각 작업 $3.50 상한. 불명확한 요청 비용은 예약액을 유지한다. 기록은 ignored `backend/data/jobs/flowmap-v2-*/budget.json`, `job.json`, `events.jsonl`에 남긴다. 영상을 완성/검증하기 전에는 manifest에 등록하지 않는다.

### 유료 v2 비교 실행과 재개

`backend/tools/run_reference_comparison.py --provider openai|anthropic`은 연결된 Desktop bridge에서만 시작한다. 제공 ZIP의 공통 facts를 재사용하고 대본부터 실제 API를 사용한다. 기본 구성은 GPT-5.4(low reasoning) 또는 Opus 5.5 생성 + Sonnet 5.5 검토이며, 75초 목표·6–8개 장면을 요청한다. 공급자별 실험 job은 $3.50 상한을 갖고, timeout 응답은 사용량을 알 수 없어 예약 비용을 유지한다. SDK의 암묵적 유료 재시도는 끈다. 실제 청구액은 공급자 대시보드로 확인해야 한다.

이 비교 스크립트는 owner API의 SQLite queue와 별개인 개발용 CLI다. `backend/data/jobs/flowmap-v2-{provider}`의 완료 파일을 재사용해 재개하며, 코드 파일이 있어도 lint 실패 상태이면 완료로 인정하지 않는다. 실행 중인 동일 job을 중복 실행하지 않는다. `responses/`에 반환된 모델 응답을, `budget.json`에 실패 요청을 포함한 사용량과 예약액을, `events.jsonl`에 단계별 시간을 보관한다.

검증을 통과한 출력만 `PYTHONPATH=backend .venv/bin/python backend/tools/export_reference_comparison.py --provider openai` (또는 `anthropic`)로 정적 웹 manifest에 등록한다. 이 명령은 원격 GitHub 배포를 하지 않는다. 원본 제공 영상은 유지하며 새 비교 영상을 같은 Flow Map 논문에 추가한다.

현재 v2 비교 실행에서는 Windows Docker Desktop build/run 및 GPT/Claude 대본→음성→Manim→검토→합성→검증이 실제로 완료됐다. 비용, 시간 및 수동 보완 범위는 [Flow Map v2 보고서](experiments/flowmap-v2/README.md)를 참조한다.

## 4. 논문 Q&A 모델 서비스 (LLaDA2.1-mini)

Q&A 모델은 owner API와 별도 프로세스로, 모델 가중치가 있는 GPU 서버에서 실행한다. 연구실 GPU는 BSM 예약 안에서만 사용하고, 서비스가 떠 있는 동안 GPU를 점유하므로 사용 후 종료한다.

```bash
# 별도 환경 (backend/requirements.txt와 분리)
uv venv -p 3.11 ENV
uv pip install --python ENV/bin/python torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
uv pip install --python ENV/bin/python transformers==5.1.0 accelerate safetensors pymupdf fastapi "uvicorn[standard]"
# 논문 PDF는 .cache/papers/<id>.pdf (npm run papers:sync)
SS_QA_MODEL=/path/to/LLaDA2.1-mini PYTHONPATH=backend \
  ENV/bin/python -m uvicorn qa.server:app --host 127.0.0.1 --port 8100
```

`backend/.env`에 `SS_QA_URL=http://127.0.0.1:8100`을 넣고 API를 재시작하면 Explore의 질문에 답변이 붙는다. 24 GB GPU 2장(fp16)에 층을 반씩 올린다. 첫 질문은 논문 prefill(약 30초)이 추가되고, 같은 논문의 후속 질문은 이를 재사용한다. `SS_QA_BACKEND=hf`와 `SS_QA_MODEL=<HF 모델>`로 autoregressive 모델(예: Qwen3-8B)을 같은 파이프라인에 연결할 수 있다. `SS_QA_PIPELINE`은 `verified`(기본) / `grounded` / `plain`이며 차이와 평가는 [DLLM_QA.md](DLLM_QA.md).

## 논문 입력 · 오류 진단 · 운영 콘솔 (2026-12-10)

생성 모듈의 입력과 실패 진단을 보강했다. 기존 stage, contract, render kit, sandbox, 소비자 UI는 바꾸지 않았다.

**논문 입력**
- `POST /api/papers/import` `{arxiv}`: 다음 형식을 받는다. 결과는 `backend/data/papers/<id>/`에 캐시하고 DB `papers` 테이블에 등록한다.
  - 지원 형식: `2401.12345`, `2401.12345v2`, `arXiv:…`, `arxiv.org/abs|pdf/…`
  - 수집 내용: abs 메타데이터, PDF 페이지 텍스트, LaTeX 원문
  - 카탈로그(`src/data/papers.json`)에 이미 있는 논문은 등록하지 않고 `catalogue: true`를 반환한다.
- `POST /api/papers/upload?source_url=…&title=…` (body: raw PDF):
  - 출처 URL은 필수다. 검사 항목: 40MB 이하, PDF 형식, 120쪽 이하, 텍스트 추출 가능(스캔본/OCR 미지원).
  - ID는 `pdf-<sha256 앞 12자리>`이다.
  - 제목은 사용자 입력, PDF 메타데이터, 첫 줄 순으로 정한다. 초록은 PDF 텍스트에서 그대로 발췌하며, 찾지 못하면 빈 값으로 둔다. 어떤 출처를 썼는지 `source_meta.json`에 기록한다.
- `GET /api/papers`: 가져온 논문 목록.
- `POST /api/papers/{id}/shorts`는 카탈로그와 가져온 논문 모두 받는다. 업로드 PDF job은 원격에서 다시 받지 않고 캐시를 사용한다.
- `src/data/papers.json`은 수정하지 않는다. 가져온 논문의 Shorts는 소비자 피드(`publishedShorts`)에 합치지 않고 운영 콘솔에서만 재생한다.

**실패 진단**
- 실패한 job에는 `error.json`이 남는다. 담기는 내용: stage, 예외 타입, category, hint, 메시지, traceback.
- 키는 마스킹한다. 이전 시도의 기록은 `error.previous.json`으로 보존한다.
- category 목록: `config` · `source_not_found` · `source_fetch` · `source_parse` · `paper_too_large` · `llm_auth` · `llm_rate_limit` · `llm_api` · `llm_truncated` · `llm_output_invalid` · `visual_code_lint` · `renderer_unavailable` · `render` · `tts` · `compose`.
- 메시지에 실제 원인을 포함하도록 고쳤다.
  - LLM: 3회 실패 시 마지막 검증 문제를 포함한다.
  - final render: stderr 마지막 줄을 포함한다.
  - ffmpeg(compose/narration): stderr를 포함한다.
- `GET /api/jobs/{id}/diagnostics`가 돌려주는 것:
  - 오류 기록
  - 완료된 stage
  - preview/final 렌더 stderr
  - `worker.log` 마지막 60줄(마스킹)

**운영 콘솔**: dev 서버에서 `http://localhost:5173/generate.html`을 연다.
- 기능: readiness, arXiv/PDF 가져오기, preset 선택 후 Generate, job 진행률, 실패 진단, `needs_review`/`published` 영상 인라인 재생.
- 소비자 화면에는 링크하지 않으며 production build(GitHub Pages)에도 포함하지 않는다.

**CLI** (`backend/`에서 `PYTHONPATH=.`):

```bash
../.venv/bin/python -m tools.generate_short --arxiv 2401.12345 --import-only            # 무료
../.venv/bin/python -m tools.generate_short --pdf p.pdf --source-url https://… --import-only
../.venv/bin/python -m tools.generate_short --arxiv 2401.12345 --until storyboard --yes # Claude 이해+대본만, 유료
../.venv/bin/python -m tools.generate_short --arxiv 2401.12345 --preset reference_quality_ko --yes  # worker 큐에 등록
```

- `--until`: `data/probes/`에서 in-process로 실행한다. 생성된 코드는 실행하지 않으며 게시 큐에도 들어가지 않는다.
- 전체 생성은 웹과 같은 SQLite queue와 worker(Docker 격리)를 사용한다.
- 유료 호출은 `--yes`가 있어야 실행된다.

## Qwen (OpenAI 호환 서버) 사용

Claude API 없이 연구실 GPU 서버의 Qwen으로 생성할 수 있다. `pipeline/providers/llm_qwen.py`는 Chat Completions만 사용하므로 vLLM, SGLang, Ollama, 외부 호스팅 API 모두 주소만 바꿔 쓸 수 있다.

`backend/.env`:

```dotenv
SS_QWEN_BASE_URL=http://<lab-gpu-host>:8000/v1   # 비우면 Qwen 비활성
SS_QWEN_API_KEY=                                  # vLLM에 --api-key를 걸었을 때만
SS_QWEN_MODEL=Qwen/Qwen3.5-9B                     # 서버 /v1/models의 id와 정확히 같아야 함
SS_QWEN_CODE_MODEL=                               # 선택: visual_code 단계 전용(Coder 계열)
SS_QWEN_VISION_MODEL=                             # 선택: visual_qa 단계 전용(VL 계열)
```

- 키가 없는 로컬 서버도 허용한다. readiness는 키 대신 `/v1/models` 응답과 요청한 모델이 실제로 떠 있는지 확인한다.
- `qwen_reference_ko` preset은 `SS_QWEN_BASE_URL`이 있을 때만 목록에 나온다. 단계별 모델 배정:
  - visual_code → `SS_QWEN_CODE_MODEL`
  - visual_qa → `SS_QWEN_VISION_MODEL`
  - 나머지 단계와, 위 둘이 비어 있을 때 → `SS_QWEN_MODEL`
- Qwen3의 thinking은 기본으로 끈다(`SS_QWEN_THINKING=0`). 응답에 `<think>` 블록이 섞여 와도 제거한다.
- `max_tokens`는 `SS_QWEN_MAX_OUTPUT_TOKENS`를 넘지 않는다. 입력과 출력 합이 vLLM의 `--max-model-len`을 넘으면 `llm_context`로 진단된다. 논문 전체가 들어가므로 32k 이상 컨텍스트를 권장한다.
- visual_qa는 이미지 입력이 필요하다. 이미지를 못 읽는 모델이면 이 단계가 실패하고, 검증이 빠진 영상은 publish할 수 없다.
- 무료 연결 점검: `cd backend && PYTHONPATH=. ../.venv/bin/python -m tools.check_qwen --image`. 서버 연결, 모델 목록, JSON 응답, 이미지 입력을 확인한다.
- 이해·대본만 먼저 실행: `python -m tools.generate_short --arxiv <ID> --preset qwen_reference_ko --until storyboard --yes`

### 연구실 GPU 서버 구성 기록 (2026-12-11, frodo)

서버: RTX 3090 24GB × 4 중 **0, 2, 3번만** 사용(1번은 사용 금지). conda env `vllm`(vLLM 0.35.0, torch 2.14+cu130), tmux 세션 `qwen`, 실행 스크립트 `~/qwen/serve.sh`, 로그 `~/qwen/serve.log`. 공인 IP이므로 `127.0.0.1:18000`에만 바인딩한다.

최종 실행 명령(`~/qwen/serve.sh`가 펼치는 내용):

```bash
CUDA_VISIBLE_DEVICES=0,2,3 vllm serve Qwen/Qwen3-VL-32B-Instruct-FP8 \
  --host 127.0.0.1 --port 18000 \
  --tensor-parallel-size 1 --pipeline-parallel-size 3 \
  --max-model-len 80000 --gpu-memory-utilization 0.92 --max-num-seqs 4 \
  --limit-mm-per-prompt '{"image": 4, "video": 0}' --enable-prefix-caching
# tmux에서: MODEL=Qwen/Qwen3-VL-32B-Instruct-FP8 MAXLEN=80000 bash ~/qwen/serve.sh
```

데스크탑 터널과 `.env`:

```bash
ssh -N -L 8001:localhost:18000 -p <ssh-port> <user>@<lab-server>
```

```dotenv
SS_QWEN_BASE_URL=http://localhost:8001/v1
SS_QWEN_MODEL=Qwen/Qwen3-VL-32B-Instruct-FP8
SS_JOB_TIMEOUT_SEC=7200
```

worker 병렬 실행: `SS_WORKER_CONCURRENCY=3 ../.venv/bin/python -m app.worker` (기본 1).

**모델 선택과 이유.** 5개 LLM 단계를 VL 모델 하나로 처리한다(visual_qa가 이미지 입력 필요).

| 시도 | 결과 |
|---|---|
| Qwen3-VL-30B-A3B-Instruct-FP8, TP=2 (GPU 0,2), 64k | 동작. head 수(32/KV 4)가 2로 나뉨. 3장 TP는 불가. P2P 미지원이라 custom all-reduce 꺼짐. KV 98k 토큰 |
| 같은 모델, PP=3 (GPU 0,2,3), 64k → 128k | 동작. KV 273k 토큰, 30k 프리필 4.1초·디코드 136 tok/s. 단 Manim 장면 코드 품질 부족: 7장면 중 3장면이 5회 수리 후에도 렌더 실패, 같은 오류(예: 오타 `MGRAy`)를 반복 반환 |
| **Qwen3-VL-32B-Instruct-FP8 (dense), PP=3, 80k** | **채택.** understand를 첫 시도에 통과하고 대본 내용 정확도가 높음. 단일 스트림 24 tok/s, 4개 동시 91 tok/s(합계) |

3090은 FP8 연산을 지원하지 않지만 vLLM이 FP8 가중치를 Marlin(W8A16) 커널로 실행한다. 8B 1장 대안은 시험하지 않았다(30B-A3B도 코드 품질이 부족했으므로 더 작은 모델은 제외).

**컨텍스트 길이.** 80,000 토큰. 논문 전체가 들어가는 understand 프롬프트가 Flow Map 논문 기준 59.7k 토큰이고, 출력 8k와 수정 재시도(이전 출력 포함)까지 약 76k가 필요하다. 64k에서는 출력 공간이 5.8k만 남아 응답이 잘렸다. 32B는 KV 여유가 80.8k 토큰이라 98k/82k 설정은 기동 실패했다. 카탈로그 21편의 understand 프롬프트는 15k–61k 토큰이다. KV가 80k 하나 분량이라 긴 understand 요청은 동시에 1개씩 처리된다.

**로컬 Qwen용 파이프라인 보강(키 없는 서버에서만 동작, 유료 공급자 경로는 그대로).**

- JSON 단계(understand, storyboard, visual_qa, judge)는 vLLM guided decoding(`response_format: json_schema`)으로 문법상 유효한 JSON만 받는다. 목록 길이는 schema의 `maxItems`로 제한한다. storyboard는 claims/fact_refs를 실제 fact ID enum으로 묶고, 최대 7장면 × 3줄로 길이를 맞춘다. 내용 규칙(숫자, 길이, 표기)을 문법으로 강제하면 모델이 깨진 문자열을 내므로 검증기에 남긴다.
- 무료 서버에서는 잘린 응답을 재시도하고(최대 6회), 검증 실패 시 이전 JSON과 문제 목록을 주어 고치게 한다.
- 인용 검증: 원문과 공백·대소문자·인라인 수식 누락 정도만 다른 인용은 **원문의 정확한 구간으로 교체**한다. 그래도 원문에서 찾을 수 없는 인용이 소수면 해당 fact를 제거한다. 교체·제거 내역은 job의 `quote_snaps.json`에 남는다. 저장되는 모든 인용은 원문 그대로다.
- 결정적 표시 보정: 한국어 TTS 숫자 읽기(`0.5`→`영 점 오`), 자막 줄바꿈, 잘못된 frame reuse 힌트 제거. 다른 문자 체계(키릴 문자 등)가 섞인 대본은 거절한다.
- 장면 코드: 렌더 오류는 Rich 박스를 걷어내고 LaTeX 로그의 실제 오류를 붙여 최대 5회 수리한다. 끝까지 렌더되지 않는 장면은 같은 내레이션·자막의 단순 대체 장면으로 바꾸고 검증 보고서의 `fallback_scenes`에 표시한다.
- 진단: 실패한 JSON 응답은 `<stage>_last_output.txt`, 수리 라운드별 오류는 `render/preview/repair_log.jsonl`에 남는다.

## 연구실 Ubuntu 데스크탑 설치 순서

Ubuntu는 Docker를 직접 쓰므로 Windows bridge가 필요 없다. 기본 `sandbox.py` 경로(network=none 등 동일한 격리)를 그대로 사용한다.

```bash
git clone https://github.com/wltschmrz/paper_reels.git && cd paper_reels && git checkout video
# 시스템 패키지 (Manim/LaTeX/FFmpeg/폰트)
sudo apt-get update && sudo apt-get install -y python3-venv ffmpeg texlive-latex-base texlive-latex-extra \
  texlive-fonts-recommended dvisvgm libpango1.0-dev libcairo2-dev pkg-config fonts-noto-cjk build-essential
# Docker (없다면) + 현재 사용자에 권한
sudo apt-get install -y docker.io && sudo usermod -aG docker $USER   # 이후 재로그인
# Python / Node
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
npm ci                                   # Node 22
# 로컬 TTS/ASR 모델, 렌더 이미지
SS_MODELS_DIR="$PWD/backend/models" bash backend/tools/fetch_models.sh
docker build -f backend/tools/Dockerfile.render -t scholarshorts-render:local backend
# 설정
cp backend/.env.example backend/.env    # SS_API_TOKEN 생성, SS_QWEN_BASE_URL 입력
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q
```

실행: 터미널 3개에서 API(`cd backend && ../.venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 8000`), worker(`cd backend && ../.venv/bin/python -m app.worker`), `npm run dev`를 띄운다. 그 다음 `http://localhost:5173/generate.html`의 Readiness가 비었는지 확인한다.
