# 통합 계획: recommendation + dllm-qa + video

`integration` 브랜치는 `origin/recommendation`(22239dd)에서 시작해 `origin/dllm-qa`(6625f3e)와 `origin/video`(6e5d4c5)를
병합한 뒤, 아래 계획에 따라 연결 코드를 추가한다. 세 원본 브랜치는 수정하지 않는다.

## 1. 브랜치별 구조와 핵심 모듈

세 브랜치 모두 `main`(f9a0f8f)에서 갈라졌다.

| 브랜치 | 바뀐 곳 | 핵심 모듈 |
|---|---|---|
| recommendation | `recommendation/`만 새로 추가 (기존 `src/`, `backend/`는 그대로) | FastAPI `scholar_rec/api.py`, SQLite `db.py`, 추천 `recommender.py`, 메일/스케줄러 `pipeline.py`, 지도 `maps.py`, 영상 연결점 `reels.py`, QA 연결점 `qa.py`, 웹 `web/` (바닐라 JS) |
| dllm-qa | `backend/qa/` 추가, owner API에 질문 엔드포인트, Vite `PaperQuestions.tsx` | `qa/server.py`(GPU 모델 서비스), `engine.py`(파이프라인), `models.py`(LLaDA/HF + 논문 prefix KV cache), `llada.py`(block diffusion), `paper.py`(PDF·표 파싱), `verify.py`(숫자·절 번호 검증) |
| video | `backend/app`, `backend/pipeline` 보강, Qwen provider, 운영 콘솔 | owner API `app/api.py`, SQLite job 큐 `app/db.py`, worker `app/worker.py`·`run_job.py`, 논문 가져오기 `app/papers.py`, 파이프라인 `pipeline/runner.py`(ingest→understand→storyboard→narration→visual_code→preview_qa→final_render→compose→validate), Docker sandbox, TTS/ASR, 진단 |

## 2. 중복 코드와 충돌 가능 파일

- **git 충돌 (해결함)**: `backend/.env.example`, `backend/app/api.py`, `docs/BACKEND.md`. 양쪽 변경이 서로 독립적이라 둘 다 유지했다.
- **기능 중복**:
  - QA 진입점이 두 개다. owner API `POST /api/papers/{id}/questions`(21편 한정)와 recommendation `POST /api/qa`. → 사용자 경로는 recommendation 쪽만 쓴다. owner API 쪽은 개발용으로 남긴다.
  - QA 화면이 두 개다. Vite `PaperQuestions.tsx`(dllm-qa 변경)와 recommendation `reels.js`의 QA 패널. → 지시에 따라 dllm-qa의 Vite QA UI 변경은 되돌린다.
  - 영상 목록이 두 곳에 있다. owner DB `shorts` 테이블과 recommendation DB `reels` 테이블. → 사용자에게 보이는 기준은 `reels`이고, `shorts`는 job 내부 기록으로만 쓴다.
  - 논문 테이블이 두 곳에 있다. owner DB `papers`(가져온 논문)와 recommendation DB `papers`(72만 편). → 기준은 recommendation이다. owner DB `papers`는 생성용 원문 캐시 색인으로만 쓴다.
- **포함하지 않은 것**: 현재 `video` 작업 폴더의 커밋되지 않은 변경(`SS_VISUAL_MODE=template`, `render_kit/templates.py`, judge 프롬프트 수정)은 브랜치에 없으므로 통합하지 않았다. 커밋되면 별도로 가져올 수 있다.

## 3. API와 데이터 schema 차이

| 항목 | recommendation | video / dllm-qa | 매핑 |
|---|---|---|---|
| 논문 ID | `arxiv:2610.20674`, `openreview:<forum>` | `2610.20674`(버전 없음), 업로드 `pdf-<sha12>` | `scholar_rec/paper_ids.py`: `arxiv:X` ↔ `X`. 그 밖의 ID는 PDF URL을 받아 업로드 경로(`pdf-…`)로 생성한다. |
| 논문 메타데이터 | snake_case (`pdf_url`, `published`, `authors` JSON) | camelCase (`pdfUrl`, `date`) | 어댑터에서 변환한다. |
| 영상 | `reels(id, paper_id, video_url, thumbnail_url, duration, style, lang, creator, transcript, meta, source)` | `shorts` 문서(`videoUrl`, `paperId`, `preset`, `validation`) + job 폴더 `out/short.mp4, thumbnail.jpg, captions.srt` | 게시된 job의 파일을 받아 `reels.register_reel`로 등록한다. `meta`에 job ID, preset, 모델, 검증 결과를 넣는다. |
| 생성 요청 | `reel_requests(paper_id, status queued/running/done/failed)` | `jobs(id, status queued/running/needs_review/published/failed/cancelled)` | `reel_requests`에 `job_id, stage, progress` 컬럼을 추가한다(migration). 상태는 pending → running → review → done / failed. |
| QA 호출 | `fn(question, context, history)` | `POST /answer {paper_id, question}` (21편, 로컬 PDF만) | `/answer`에 `pdf_url`, `context`, `history`를 추가한다. PDF가 없으면 내려받는다. |
| 인증 | 사용자 세션 쿠키 | owner 토큰 `X-SS-Token` | 브라우저는 세션 쿠키만 쓴다. owner 토큰은 recommendation 서버의 환경변수에만 둔다. |

## 4. 모듈별 통합 방식

### QA
1. `backend/qa/server.py`의 21편 제한을 없앤다. `pdf_url`이 오면 허용된 호스트(arxiv.org, openreview.net)에서 크기와 형식을 검사하며 내려받아 `SS_QA_PAPERS/<안전한 ID>.pdf`에 캐시한다. 오류는 코드로 구분한다: 다운로드 실패 502, PDF 아님 422, 모델 미준비 503.
2. `engine.answer(..., context, history)`: 영상 transcript, 질문한 시점의 내레이션, 최근 대화를 **논문 본문 뒤**에 붙인다. 논문 prefix KV cache, 검증, 재생성 단계는 그대로 둔다.
3. `recommendation/scholar_rec/qa_client.py:answer`를 `SR_QA_BACKEND`로 연결한다. HTTP 호출에 timeout을 두고, 연결 실패나 timeout이 나면 사용자에게 보일 오류 메시지와 함께 예외를 낸다.
4. `qa.ask`는 실패한 질문을 저장하고 오류를 돌려준다. 저장된 질문은 `qa-pending`으로 나중에 다시 답한다. 웹 QA 패널은 "연결 안 됨"과 "답변 실패"를 구분해 보여준다.

### 영상 생성
1. `recommendation/scholar_rec/reel_generator.py:submit`을 `SR_REEL_GENERATOR`로 연결한다. 이 함수는 job을 owner API에 넣기만 하고 바로 반환하므로 서버가 막히지 않는다.
   - 진행: arXiv면 `/api/papers/import`, 그 밖에는 PDF를 받아 `/api/papers/upload` → `/api/papers/{id}/shorts` (Claude preset).
2. `reels.sync_generation()`이 job 상태를 주기적으로(서버 스레드, CLI) 확인한다.
   - `published`가 되면 영상, 썸네일, SRT를 받아 `register_reel`로 등록한다.
   - `SR_REEL_AUTO_PUBLISH=1`이면 검증을 통과한 `needs_review` job을 owner API의 publish로 게시한다. publish API 자체가 검증 실패를 거부한다.
3. 관리자만 생성할 수 있다. `SR_ADMIN_EMAILS`(그리고 `users.is_admin` migration)에 해당하는 사용자의 요청만 job을 만든다. 일반 사용자 요청은 저장만 된다.
4. 이미 영상이 있는 논문, 또는 진행 중인 요청이 있는 논문은 다시 생성하지 않는다.
5. Claude 전용: preset의 5개 LLM 단계를 모두 `anthropic`으로 고정한다. 생성은 `SS_ANTHROPIC_MODEL`, 검토(visual_qa, judge)는 `SS_ANTHROPIC_REVIEW_MODEL`을 쓴다. Qwen provider 코드는 남기되 `SS_QWEN_BASE_URL`이 비어 있으면 비활성이다.
6. 일괄 등록(최대 30편):
   - `reels import-jobs`: owner DB에서 게시된 job을 등록한다.
   - `reels scan`: inbox 폴더를 등록한다.
   - `reels generate-batch FILE --yes`: 유료 생성을 큐에 넣는다. 이미 영상이 있는 논문은 건너뛴다.

### DB
- 기존 테이블은 지우거나 비우지 않는다. `db.init()`에서 `ALTER TABLE … ADD COLUMN`만 쓴다: `users.is_admin`, `reel_requests.job_id/stage/progress/requested_by`.
- 영상 생성 job DB(`backend/data/scholarshorts.sqlite`)는 내부 작업 관리용으로 따로 유지한다.

## 5. 최종 architecture와 실행

```
브라우저 ──HTTPS──> recommendation 서버 :8618 (공개; 웹 + /api + /media/reels)
                     │  SR_QA_BACKEND=scholar_rec.qa_client:answer
                     ├─HTTP(내부)─> QA 모델 서버 :8100 (GPU, 127.0.0.1 또는 SSH 터널)  backend/qa/server.py
                     │  SR_REEL_GENERATOR=scholar_rec.reel_generator:submit  (+ X-SS-Token)
                     └─HTTP(내부)─> owner API :8000 (127.0.0.1)  backend/app/api.py
                                       └─ SQLite job 큐 ─> worker (backend/app/worker.py)
                                             └─ Claude API + Docker sandbox(Manim) + TTS/ASR + FFmpeg
```

- 실행 환경 세 개를 분리한다.
  - `recommendation/.venv`: requirements.txt
  - `.venv`: backend/requirements.txt, worker용
  - QA `ENV`: torch, transformers 5.1, pymupdf
- 공개 포트는 8618 하나다. owner API와 QA 서버는 127.0.0.1에만 바인딩한다.
- 키와 토큰은 `recommendation/.env`, `backend/.env`에만 둔다. 두 파일은 git에서 제외된다.

## 6. 검증 계획

1. 로그인과 추천: 스냅샷을 복원한 DB와 데모 사용자로 API를 호출해 digest를 확인한다.
2. 영상 조회: 데모 영상을 등록하고 feed를 확인한다. `/media/reels` 범위 요청을 재생 가능 여부의 근거로 삼는다.
3. QA: GPU가 없으므로 실제 LLaDA는 **검증 불가**다. 대신 계약 테스트를 한다. 가짜 모델을 끼운 실제 `qa/server.py` + PDF 다운로드 + recommendation 어댑터로 확인한다.
4~6. 영상 생성:
   - 유료 Claude 호출은 하지 않는다. 키 없이 요청 → 409 차단 경로를 확인한다.
   - job 상태 동기화는 실제 Claude 파이프라인 출력 영상(`public/videos/flowmap-v2-anthropic.mp4`)을 게시된 job으로 꾸며 검증한다. 등록 → Shorts 피드 반영까지 확인한다.
   - 실제 생성은 **미검증**으로 표기한다.
- regression: `backend/tests`(80개), `recommendation/tests`(7개), `npm test`, `npm run build`.
