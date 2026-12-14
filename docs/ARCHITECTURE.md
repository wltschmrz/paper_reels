# 구현 구조와 확장 계약

## 현재 구조

```text
src/
  App.tsx                   화면·검색·필터·논문 상태 및 모달 조합
  components/PaperCard.tsx   Paper Feed / Paper Shorts 공용 카드
  components/Explore.tsx     video-first 탐색, 평가·댓글·follow
  components/Studio.tsx      설명 설정과 preset 입력
  components/Modal.tsx       native dialog (focus / Escape)
  hooks/useLocalState.ts     브라우저 영속 상태
  data/papers.json           수집한 원문 메타데이터 20편
  data/shorts.json           가상 사용자 데모 12개 및 실제 영상 manifest
  types.ts                  Paper / Short / Preset / Job 계약
  styles.css                반응형 레이아웃 및 디자인 토큰
public/previews/             PDF 1페이지 이미지 20개
public/videos/               사용자 샘플 MP4 위치
scripts/collect_papers.py    arXiv 메타데이터·PDF 수집과 rasterization
```

원본 PDF는 `.cache/papers/`에만 보관하고 git에서는 제외한다. 미리보기와 출처를 함께 제공한다. arXiv의 최신 메타데이터를 가져오므로 후속 버전에서 제목이나 저자 표기가 바뀔 수 있다. curated 목록은 최신 자동 추천 feed를 의미하지 않는다. 각 논문의 날짜와 수집일을 별도 저장한다.

Paper Feed ↔ Paper Shorts는 같은 search/topic/sort 상태와 Paper 리스트를 공유한다. 저장된 생성 설정은 job별 snapshot으로 고정한다. 데모 job은 20초 후 ready가 되고 **videoUrl=null, demo=true**인 Short preview를 만든다. 재시작 시 경과 시간으로 완료되지만 실제 worker나 rendering이 아니다. 취소 job은 결과를 만들지 않는다. 데모 프리뷰는 실제 영상 수에 포함하지 않는다. 브라우저 localStorage 키는 `ss-*`이며 다른 사용자와 공유되지 않는다.

## 실제 서비스 단계

```mermaid
flowchart LR
  UI[React frontend] --> API[FastAPI]
  API --> DB[(Supabase Postgres / Auth)]
  API --> Q[Durable generation queue]
  Q --> W[Isolated Python worker]
  W --> P[PDF analysis / source claims]
  P --> S[Shared script / storyboard]
  S --> M[Manim / LaTeX + TTS]
  M --> F[FFmpeg + captions]
  F --> V[Validation]
  V --> O[Object storage]
  V --> DB
  UI --> O
```

`Paper 1:N Short`, `User 1:N Short`, `Preset 1:N GenerationJob`. 단일 API 요청이 render를 기다리지 않는다. 실제 구현 시 `POST /generation-jobs` → 202 + id; `GET /generation-jobs/:id` polling/SSE; `POST /generation-jobs/:id/cancel`; `GET /papers/:id/shorts`. job 상태는 queued / analyzing / scripting / rendering / validating / ready / failed / cancelled. DB 상태는 worker만 권한 내에서 갱신한다.

Short asset 생성 후 URL을 제공하며 validation 또는 moderation이 실패하면 publish하지 않는다. 비용 추정은 실제 provider price와 usage를 기반으로 서버에서 수행한다. frontend에는 비밀 키나 모델 실행 코드를 넣지 않는다. GitHub Pages는 정적 frontend만 제공한다.

## 현재 범위의 한계

인증, 공유 DB, 실제 모델 API, 실제 render, 결제, 자동 추천 학습, 실사용 creator 프로필은 후속 단계다. Creator Studio는 로컬 프리셋과 activity만 제공한다. 댓글·follow·평가는 브라우저 데모다. 탐색에는 가상 사용자 8명의 데모 Shorts 12개가 있으며 실제 영상은 없다. 직접 만든 SVG 썸네일은 `public/thumbnails/`, 재생성 스크립트는 `scripts/create_demo_shorts.py`에 있다. 댓글 입력은 항상 표시하며 실제 사용자 댓글·평가는 localStorage에만 저장한다. 외부 샘플 등록 후 실영상 검증이 필요하다.

## 현재 backend 구현 추가

참조 ZIP을 `backend/`에 도입하고 FastAPI/SQLite/worker 구조를 구현했다. 이 문서 위의 Supabase 구성은 향후 멀티유저 구조이며, 현재 로컬 owner backend의 실행 계약은 [BACKEND.md](BACKEND.md)를 따른다. API 키는 서버 env에서만 읽고 Vite는 owner token을 서버 프록시에만 사용한다. 생성 단계와 render kit는 reference를 유지하며 generated Python은 Docker 격리 경로로만 실행한다. Docker가 없는 현재 환경에서는 새 생성이 차단된다. golden regression만 hash가 같은 원본 코드에 한해 로컬로 실행한다.

`src/components/ShortCover.tsx`는 데모/실제 영상 공통 썸네일이다. 제공받은 Flow Map 샘플 1개와 데모 12개를 구분한다. 서버에서 게시한 결과는 `/api/shorts`로 읽어 정적 manifest와 합친다. 기존 댓글/반응은 localStorage이고, 서버 timestamp→fact 신고 API는 별도로 구현했다.

### Budgeted Drifting comparison

`backend/experiments/`는 production worker와 분리한 수동 실행 실험이다. GPT‑5.4 mini / Claude Sonnet 5.5가 arXiv:2602.04770v2의 PDF 전체 텍스트에서 근거·한국어 대본·장면 JSON을 생성한다. 정확한 원문 인용과 모델 자체 사실 검토를 거친다. 현재 컨테이너에 Docker 격리 기능이 없어 **생성 Python은 실행하지 않는다**. 대신 직접 작성한 `visuals.py`가 여섯 가지 고정 애니메이션에 JSON 텍스트만 넣고 로컬 TTS 및 FFmpeg로 합성한다. 기존 Manim 자동 코드 생성 파이프라인과 구별되는 baseline이다. 자유로운 시각화 코드 생성 성능 비교가 아니다.

공급자별 $1 비용 상한을 요청 전에 보수적으로 예약하며, SDK 자동 재시도를 끈다. 응답 중단/실패로 usage가 없으면 예약액을 유지한다. 실제 토큰·수정 요청·단계 시간은 ignored `backend/data/experiments/*/report.json`에 기록한다. 키/전체 환경은 기록하지 않는다. 완료 결과를 검토한 뒤 정적 manifest로 등록한다. API worker의 Docker 요건은 완화하지 않는다.

### 논문별 Shorts 이동

초록 카드의 `쇼츠 버전 보기`와 논문 상세의 같은 버튼은 `shortsPaperId`를 설정해 해당 논문의 Shorts 목록만 표시한다. 검색/주제/정렬 상태는 그대로 유지하며 `초록 목록으로` 또는 `전체 쇼츠 목록`으로 범위를 해제할 수 있다. 영상이 없는 논문에서도 생성 진입용 empty state를 볼 수 있다. 영상 타일을 선택한 후에만 Explore로 이동한다.

### Inline paper cards (supersedes scoped Shorts page)

초록 화면에서 쇼츠 버튼을 누르면 `flippedPapers`에 해당 ID만 토글하여 카드 내부만 전환한다. 다른 논문·검색·정렬·페이지는 유지한다. 다시 누르면 초록으로 돌아온다. 각 카드의 ResizeObserver가 실제 가용 폭으로 열 수를 계산하며, Shorts 개수가 마지막 행을 정확히 채우면 Your Perspective 타일을 생략한다. 빈 슬롯이 있으면 남는 칸만 사용한다. 모바일 썸네일 최소 폭을 낮춰 일반 휴대폰에서는 두 개를 나란히 볼 수 있다. reduced-motion에서는 전환 애니메이션을 끈다.

### Email Digest Preview (2026-10-20)

현재 MVP를 보존하는 독립 frontend 화면이다. `App.tsx`가 `#/digest-preview`와 hashchange를 감지한다. 기존 state 기반 view는 유지하고 router dependency는 추가하지 않는다. 해시 경로이므로 GitHub Pages repository subpath에서 직접 접근·새로고침 시 서버 fallback이 필요 없다. footer 링크, browser back/forward, 기존 sidebar 탐색이 가능하다.

- `src/data/digestMockData.ts`: 출처가 있는 기존 paper catalogue 4개를 참조하며 시연 score/count/email metadata를 분리한다. 실시간 추천이 아니다.
- `src/pages/DigestPreviewPage.tsx`, `digest.css`: beige/cream/orange email preview, metadata, CTA 및 독립 CSS.
- `src/components/digest/DigestPaperCard.tsx`: 실제 저자·날짜·원문 링크와 예시 relevance score.
- Play the Digest는 digest 순서대로 논문별 첫 실제 영상만 선택한다. Watch Shorts는 해당 논문의 모든 실제 영상을 제공한다. 공통 Modal 및 asset resolver를 재사용하며 마지막 영상 이후 종료 메시지를 표시한다. 영상이 없으면 생성 완료를 가장하지 않고 설명 modal을 제공한다.
- Manage Preferences는 기존 브라우저 관심사 modal이다. 구독/해지/발송/랭킹 모델/스타일 변형은 구현하지 않는다.

백업: `legacy-mvp-before-digest-2026-10-20` tag (`7708aaf`) 및 로컬 `.cache/backups/legacy-mvp-before-digest-2026-10-20.bundle`. bundle은 ignored이며 API 키와 ignored backend runtime 데이터가 포함되지 않는다. 기존 사이트를 별도 폴더에서 확인하려면 `git worktree add ../paper_reels-legacy legacy-mvp-before-digest-2026-10-20`. 이는 backend 데이터 복원이 아닌 버전 관리된 코드·정적 미디어 복원이다.

### 소비자 화면에서 생성 분리

`App`에서 Studio/BackendJobs mount, 생성 상태·시뮬레이션 타이머, 생성 CTA를 제거했다. `PaperCard`와 `Explore`의 onGenerate 계약도 제거한다. Shorts가 없는 카드에만 비대화형 availability 안내를 제공하고 기존 영상 행의 빈 칸은 그대로 둔다. Studio 및 backend 코드는 공급자 도구/legacy 참조를 위해 유지하며 소비자 화면에서는 실행하지 않는다. 브라우저의 기존 ss-jobs/ss-presets를 지우지 않는다.

Email preview의 최신 디자인은 사이트의 `--teal`, `--dark`, `--border` 토큰을 공유하며 white/mint 배경을 사용한다. 상단 header와 footer 모두 hash 링크를 제공한다. 모바일 header에서는 링크 텍스트를 숨기고 Mail 아이콘과 aria-label을 유지한다.

### 데모 explanation style

`src/data/explanationStyles.json`이 Intuition / Geometry / Mathematics 라벨·설명·색상의 공통 정의다. `Short.explanationStyle`과 `editorialFocus`는 선택 필드이며 실제 영상에는 추가하지 않는다. `ShortCover`는 demo=true + videoUrl 없음 + 스타일 정의가 있는 카드에만 새 배지·색상·관점 부제를 적용한다. Explore에서는 해당 논문에 맞춘 설명 초점을 표시한다.

`scripts/create_demo_shorts.py`는 기존 manifest 순서를 유지하고 명시적으로 나열된 미제작 demo ID 12개만 갱신한다. videoUrl이 있으면 demo 플래그와 무관하게 건너뛴다. 기존 실제 영상, 사용자 추가 항목과 파일에는 쓰지 않는다. 후킹의 근거는 papers.json의 원문 abstract이며 SVG는 설명용 개념도다.

### 공개 피드 숨김 / 고정 폭 스타일 슬롯

App에서 정적+remote manifest를 합친 후 Drifting baseline 두 ID를 제외한 배열을 모든 소비자 화면에 전달한다. 미디어와 원본 메타데이터는 그대로 보존한다. PaperCard는 실제 영상이 없는 논문에 한해 explanationStyles에 정의된 세 스타일 중 현재 시안이 없는 슬롯을 점선으로 표시한다. ResizeObserver 기반 열 계산을 제거하고 CSS auto-fill 190px / mobile 2열을 사용하여 필터와 결과 수에 따른 폭 재분배를 방지한다.

공란과 데모 시안은 I → G → M 순서의 슬롯 배열 하나로 렌더한다. 같은 스타일에 여러 시안이 있으면 그 슬롯 안에서 기존 순서를 유지한다. 실제 영상이 있는 기존 Flow Map 목록은 순서를 변경하지 않는다.

`flippedPapers`는 페이지 기본 보기의 반대 상태를 뜻한다. 실제 shorts 모드는 `(view === "shorts") !== flippedPapers.includes(id)`로 결정한다. `switchView`의 papers/shorts 이동은 flip 상태를 초기화하며 검색·필터·정렬은 유지한다. 상세의 쇼츠 보기 action은 현재 view에 맞춰 원하는 face를 강제하고, Explore에서는 paper view로 이동한 뒤 해당 카드만 쇼츠로 연다.

### Explore viewport / independent scrolling

Explore app-body는 100dvh flex container이며 main은 min-height:0으로 남은 공간을 채운다. footer는 이 view에서 숨기고 header digest 진입은 유지한다. Desktop은 영상/액션/독립 info 패널, mobile은 영상 행+info 행이다. reel-info는 overflow-y:auto 및 overscroll-behavior:contain으로 스크롤 체이닝을 막는다. Explore main에 passive:false wheel listener를 등록하여 info/form/dialog/ctrl-wheel을 제외한 wheel로 쇼츠를 전환한다(700ms 제한). 새 쇼츠에서는 info scrollTop을 초기화하며 댓글 버튼은 info 패널만 스크롤한다. 기존 영상 위 swipe와 방향키, 명시적 이전/다음 버튼도 유지한다.

### Unified Explore frame

reel-stage는 크기가 확정된 grid cell이자 size query container다. 자식 reel-shell은 stage의 가용 폭/높이(상하 여백 제외) 중 작은 쪽으로 9:16 크기를 결정하고 중앙 정렬한다. video와 demo placeholder 모두 absolute inset:0으로 동일한 프레임을 채워 원본 video intrinsic size가 grid에 영향을 주지 않는다. 공통 caption 스타일을 적용하고, Explore 상단 탭 JSX는 제거했다. feed 화면의 탭은 유지한다.

### Explore TL;DR / paper questions
`src/data/paperInsights.json`은 papers.json의 21편 abstract에 근거한 AI 작성 TL;DR, 예시 질문/답변, 출처와 정적 작성 표시를 보관한다. Explore 본문에는 긴 abstract 대신 TL;DR을 표시하고 기존 paper detail modal로 전문 초록을 연결한다. `PaperQuestions`는 `ss-paper-questions` localStorage를 paper ID로 묶어 같은 논문의 여러 쇼츠가 질문을 공유한다. 기존 ss-comments는 삭제하지 않는다. 사용자 질문에 예시 답변을 자동 연결하지 않으며, 실시간 답변·공개 저장이 없는 상태를 명시한다. 이후 서버의 논문 근거 검색/LLM 응답 API로 교체할 경계는 이 컴포넌트다. 평가는 기존대로 short ID별로 저장한다.

Q&A 영문 정리: `ss-paper-questions-v2`로 전환하고 Explore 진입 시 기존 `ss-paper-questions` 테스트 데이터를 제거한다. 정적 예시는 접힌 details 대신 기본 대화로 렌더하며 작은 Example 라벨과 원문 출처를 유지한다. 영상 manifest는 변경하지 않고 Explore의 recordedStyles에서 기존 대본을 기준으로 원본/Claude=Geometry, GPT=Mathematics를 표시한다. TL;DR과 모든 예시 질문/답변을 영어로 제공한다.

최신 Q&A 표시: 질문은 `Researcher1349` 등의 seeded 사용자명과 `Q.` 기호를 사용한다. UI에서 Source: Abstract 및 긴 예시 안내를 제거했다. 요약/답변은 초록만이 아닌 본문의 해당 방법·정리·조건을 재검토했으며, sourceSection/sourcePages/sourcePdfUrl/sourcePdfSha256를 데이터에 보존한다. 검토 범위와 주요 수정은 `docs/PAPER_INSIGHTS_REVIEW.md`에 기록했다. 공개 사용자나 실시간 API 답변이 아니라 제품 시연용 정적 대화다.

### Live paper Q&A (discrete diffusion LLM)
`PaperQuestions`는 질문을 저장한 뒤 owner API `POST /api/papers/{id}/questions`를 호출한다. API는 `SS_QA_URL`의 Q&A 모델 서비스(`backend/qa/server.py`, GPU 서버에서 실행)로 전달하고 답변·모델명만 돌려준다. 연결되지 않은 환경(GitHub Pages, 서비스 미실행)에서는 기존처럼 질문만 저장하고 "Saved · AI replies coming soon"을 표시한다. 받은 답변은 질문과 함께 `ss-paper-questions-v2`에 저장한다.

`backend/qa/`: `paper.py`(PDF 본문, 표를 셀 단위 줄로 재기록, BM25 검색), `verify.py`(답변의 숫자·Section/Theorem/Table/page가 논문에 있는지, 표 값이 질문/문장이 가리키는 행·열·표와 맞는지 검사), `engine.py`(논문 전체를 앞에 두고, 표 질문이면 관련 구절과 값 순서로 정렬한 표 열을 질문 바로 앞에 반복, 검증 실패 시 1회 재생성 후 남은 근거 없는 문장 제거; 기본 `verified`), `models.py`(LLaDA2.1-mini block diffusion / HF autoregressive, 논문별 prefix KV cache), `llada.py`(KV cache를 쓰는 block-diffusion decoding). 평가와 결과는 [DLLM_QA.md](DLLM_QA.md).

## 통합 서비스 (2026-12-14)

`integration` 브랜치는 recommendation 웹(`recommendation/`)을 사용자 화면의 기준으로 삼는다.
- **QA**: `scholar_rec.qa_client`(SR_QA_BACKEND)가 `backend/qa/server.py`를 호출한다.
  - 21편 제한을 없앴다. PDF는 허용된 호스트에서 받아 캐시한다.
  - 영상 transcript, 멈춘 시점, 대화 기록은 논문 뒤에 붙인다.
- **영상**: `scholar_rec.reel_generator`(SR_REEL_GENERATOR)가 owner API에 Claude preset job을 넣는다. `reels.sync_generation`이 상태를 따라가다가 게시된 영상만 `reels`에 등록한다.
- **권한**: 관리자만 생성을 시작한다.
- **Vite QA UI**: dllm-qa의 Vite QA UI는 쓰지 않는다.

자세한 실행 방법은 [INTEGRATED_SERVICE.md](INTEGRATED_SERVICE.md), 설계는 [INTEGRATION_PLAN.md](INTEGRATION_PLAN.md).
