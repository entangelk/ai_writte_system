# 2026-12-08 작업 로그

## Goals

- 핸드오프에서 사용자가 가리킨 스토리라인 시각화 항목을 찾고 착수 범위를 확인한다.

## Completed work

- 12월 5일 구상과 최신 핸드오프를 대조했다. 타임라인은 승인된 사건과 떡밥을 회차순으로 보는 기능이며, 12월 7일 게이트 보강안도 다음 작업 목록에 있다.
- [착수 결정 브리프](../../plans/storyline-timeline-decisions.md)에 조회 먼저, 별도 계획 저장, 작품 기억 편집의 세 방식을 정리했다. 핸드오프와 계획 인덱스에서 브리프로 바로 이동할 수 있다.
- 프로젝트 설정에 스토리라인 탭을 추가했다. [조회 API](../../../services/application/app/routers/storyline.py)는 현재 승인된 사건·떡밥을 원고 회차순으로 배치한다. 장면 이름과 원고 인용을 펼칠 수 있고 장면의 원고 화면으로 이동할 수 있다.
- 원고 근거와 스냅샷의 장면 ID를 프로젝트 단위로 일괄 조회한다. 확인된 질문·답 근거의 회수 연결로 회차 차이를 계산한다. 원고 재배치로 답이 앞서는 경우도 현재 회차 순서로 표시한다. 참고용 `horizon` 값은 계산에 사용하지 않는다.

## Issues found

- 떡밥 회수 연결은 후보 사이에 기록된다. 승인된 기억을 보여 주는 화면에서 실제 회수 회차를 표시하려면 승인 상태와 원고 근거를 함께 확인해야 한다.
- 질문이 이미 검토를 마친 뒤 분석된 답은 경우에 따라 기존 분석 흐름에서 회수 관계가 생성되지 않는다. 현재 승인 기억에 답은 있고 유효한 연결이 부족한 경우 화면은 회수 회차를 확인할 수 없다고 안내한다.

## Decisions

- 오너가 조회 먼저(A)를 승인했다. 실제 원고 근거로 회차와 회수를 확인하는 화면부터 사용한다. 회수 예정 편집은 후속 결정으로 남겼다.

## Verification

- OpenAPI에서 프런트 타입을 재생성하고 TypeScript 검사, Vite 빌드, Vitest 전체 565개를 통과했다. Chromium에서 가상 작품으로 직접 진입해 1440px과 320px의 가로 넘침, 근거 펼침, 장면 링크, 회수 상태를 확인했다.
- 접근 권한과 관리자 표면 집중 회귀는 167개와 1,465개 서브테스트가 통과했다. 최종 스토리라인, MongoDB 근거 조회, 문서 인덱스 집중 회귀는 25개와 330개 서브테스트가 통과했다. 승인 API로 가상 떡밥의 그룹 승인을 접수하고 워커를 돌려 1화 등장과 2화 회수, 1화 간격이 조회되는 것도 확인했다.
- 테스트 전용 MongoDB에서 `python3 -m pytest -q` 전체 3,332개와 서브테스트 5,291개가 통과했고 1개는 건너뛰었다. 문서 상태 표기와 계획 문서 수, SoT 버전 표기는 인덱스 검증 결과에 맞춰 동기화했다.
- 체크포인트 `835083cf` 기준으로 아래 두 변이가 지정한 회귀 테스트를 실패시키는 것을 확인했다. 각 파일을 원상복구한 뒤 작업 트리가 깨끗함을 확인했다.

| 방향 | 변이 | 실패한 테스트 |
|---|---|---|
| 과소 제한 | [회수 후보 조회 결과](../../../services/application/app/routers/storyline.py#L87)의 `CONFIRMED` 필터 제거 | `test_storyline_requires_approved_resolution_evidence_and_calculates_gap[True]`에서 검토 대기 중 회수 위치가 생김 |
| 과대 제한 | [회차 간격 계산](../../../services/application/app/routers/storyline.py#L139)에 질문과 답의 회차가 서로 달라야 한다는 조건 추가 | 같은 테스트에서 정상적인 같은 회차의 간격 0이 사라짐 |

## Next steps

- 회수 계획을 열 때 예정 회차 저장 위치와 기억 수정·병합 뒤의 연결 정책을 확정한다.

## 후속 작업 착수 검토

- 다음 작업 요청에 맞춰 스토리라인 확장과 집필 검사 보강의 착수 조건을 확인했다. 스토리라인의 회수 예정 편집은 계획의 저장 위치와 재정렬 시 의미를 함께 정해야 한다. [회수 예정 편집 착수 결정](../../plans/storyline-timeline-decisions.md#회수-예정-편집-착수-결정)
- 별도 계획에 회차 번호를 기록하는 방식을 추천했다. 미래 회차를 미리 지정할 수 있고, 작품 기억의 최신 버전이 바뀌어도 같은 기록의 최초 버전을 기준으로 계획을 유지할 수 있다. 기존 병합 기능은 인물 기억에 한정돼 떡밥 계획 편집의 첫 구현과 독립이다.
- 집필 검사 보강을 선택하면 12월 7일 보강안에 따라 D2 문맥을 고정하고 프롬프트 비교부터 진행한다. [게이트 보강안](../../plans/05-writing-gate-decisions.md#게이트-판정-보강안-2026-12-07-제안)

## 회수 예정 편집 (SoT v1.9.18)

- 오너는 작가가 작품 초반부터 가진 계획을 기록하고 집필 중 수정해 순서를 다시 볼 수 있어야 한다고 했다. 승인된 떡밥의 회수 예정 번호를 별도 저장하고, 원고 회차순과 회수 예정순을 선택하도록 했다.
- 계획은 최초 기억 ID를 따라가므로 기억 본문의 새 버전이나 원고 장의 재정렬 뒤에도 이어진다. 실제 회수는 기존 승인 근거로 표시하고, 기존 예정과 함께 볼 수 있다. 보관 작품에서는 조회만 허용한다.
- 저장·삭제·작품 파기를 MongoDB에서 검증한다. 명시적인 사용자 저장이라는 장면 메모 선례에 따라 예정이 바뀐 건만 활동에 기록하고 같은 번호나 삭제 요청을 다시 보내도 행이 늘지 않도록 했다.
- 집중 회귀에서 권한·저장·활동·문서 202개와 서브테스트 1,841개가 통과했다. 프런트 전체 567개와 빌드가 통과했고 Chromium의 1440px·320px 화면에서 저장 후 재정렬과 가로 넘침을 확인했다. 초기 전수에서 발견한 활동 분류 누락은 변경 행을 기록하고 기존 타임라인 문구를 추가해 수정했다.
- 초기 전체 백엔드 실행은 활동 분류 한 건 실패, 3,333개 통과, 1개 건너뜀으로 끝났다. 활동 분류 보정 후 해당 가드를 포함한 변경 범위를 재검증했다.

| 방향 | 변이 | 실패한 테스트 |
|---|---|---|
| 과소 제한 | [예정 편집 라우트](../../../services/application/app/routers/storyline.py)의 `if project.archived:`를 `if False:`로 바꿈 | `test_plan_persists_for_future_chapters_and_across_memory_edits`에서 보관 작품 쓰기가 200으로 성공함 |
| 과대 제한 | [기억의 최초 버전 탐색](../../../services/application/app/memory/service.py)의 `while entry.supersedes is not None:`을 `while False:`로 바꿈 | 같은 테스트에서 기억이 새 버전으로 바뀐 뒤 예정이 사라짐 |

두 변이 모두 체크포인트 `81fc72e0`의 파일을 원상복구했고 작업 트리가 깨끗함을 확인했다.

## 집필 검사 프롬프트 보강 (SoT v1.9.19)

- 오너는 회수 예정 편집과 함께 집필 검사를 보강해 달라고 했다. 기존 D2 기억 입력을 고정하고, v4 프롬프트에서 같은 인물·시점·관점의 사실끼리 대조하도록 보강했다. 작품 내 승급과 소속 변경, 회상, 인물의 거짓말은 해당 시점과 문장 맥락으로 판정한다. 파서와 수정 루프의 계약은 유지했다.
- 격리된 앱에서 테스트 계정으로 실제 로그인하고 `POST /projects/{project_id}/writing/gate`를 호출했다. [골든 셋 10건](../../../tests/fixtures/writing_gate_api_goldens.json)과 [금지·POV·근거 부족 대조군](../../../services/application/app/writing/gate_quality.py)을 각 버전에서 세 번씩 호출했다. 사례별 문맥과 D2 승인 기억, 8,192 입력 토큰 예산을 고정했다. 같은 사례에서는 순차 호출했고 버전의 선후를 번갈아 배치했다. 가상 원고와 메모리 저장소를 사용했다.
- 기대 판정·근거 일치는 26/39에서 34/39로 늘었다. 정상 승급은 1/3→2/3 통과했고, 정상 사례 전체는 12/15→14/15였다. 정상 원고가 200 응답에서 통과하지 않은 횟수는 각 버전 한 번이다. 실제 위반의 지정 근거 일치는 15/15→14/15, 기대 `revise`와 근거 일치는 8/15→14/15였다. v4에서 줄어든 근거 일치 한 건은 출력 형식 실패였다. 연속성 위반 과차단은 7회→0회, 명시적 금지·POV 차단은 두 버전 모두 6/6이었다.
- 근거 부족 대조군은 두 버전 모두 `pass` 두 번과 `revise` 한 번이었다. 출력 형식 오류는 각 한 건이었고, v3에만 504가 한 건 더 있었다. 이 표본에서는 v4의 연속성 과차단이 재발하지 않아 서버 처리 결정을 열지 않았다.
- v4 실험에 사용한 문자열과 실행 코드의 프롬프트가 바이트 단위로 일치함을 확인했다. 프롬프트·API·수정 루프와 스토리라인 집중 회귀는 104개와 서브테스트 163개, 문서·타입 검사 회귀는 28개와 서브테스트 333개가 통과했다.

| 방향 | [v4 프롬프트](../../../services/application/app/writing/gate_prompt.py)의 변이 | 실패한 테스트 |
|---|---|---|
| 과소 제한 | 같은 시점의 수정 가능한 위반에 `revise`를 지정하는 문장을 `A direct, repairable contradiction may pass.`로 바꿈 | `test_v4_checks_time_and_perspective_without_weakening_real_violations`의 `same story moment is continuity with revise` 셀 |
| 과대 제한 | 설명된 승급·소속 변화·소지품 변경을 허용하는 문장을 `Reject any departure from an earlier observation.`으로 바꿈 | 같은 테스트의 `An explained change (promotion, change of affiliation, change of possession)` 셀 |

체크포인트 `a76a6e8d`의 파일을 원상복구하고 작업 트리가 깨끗함을 확인했다.

- 두 기능의 최종 코드에서 집필·스토리라인·권한·활동·MongoDB·문서·타입 회귀를 함께 실행했다. 백엔드 777개와 서브테스트 2,180개가 통과했다. 프런트 전체 567개와 빌드가 다시 통과했고 OpenAPI 재생성 결과가 커밋된 타입과 일치했다.

## 전체 테스트와 집필 검사 골든셋 재실행

- 오너 요청에 따라 `524a20fb` 기준 전체 백엔드·프런트엔드 테스트와 집필 검사 API 골든셋을 실행했다. [가상 원고 10건](../../../tests/fixtures/writing_gate_api_goldens.json)과 [금지·POV·근거 부족 대조군 3건](../../../services/application/app/writing/gate_quality.py)을 `writing_gate_v4`에서 각각 3회씩 평가했다. 이전과 같은 승인 기억과 8,192 입력 토큰 예산을 썼고, 격리된 앱에서 로그인과 API 요청을 거쳤다.

| 집필 검사 재실행 항목 | 결과 |
|---|---:|
| 기대 판정과 근거 일치 | 33/39 |
| 정상 원고 통과 | 13/15 |
| 실제 연속성 위반의 `revise`와 근거 일치 | 14/15 |
| 연속성 위반의 과도한 차단 | 0/15 |
| 명시적 금지·POV 위반 차단 | 6/6 |
| 근거 부족 시 `retrieve_more` | 0/3 |

- HTTP 200이 37회, 모델 출력 검증 실패(502)가 2회였다. 정상 승급은 `pass`·`revise`·502 각 1회였고, 인물 관계 위반은 `revise` 2회·502 1회였다. 근거 부족 지문은 세 번 모두 `pass`였다.
- 프런트 첫 실행에서 장면 메모의 세션 게이트 테스트가 제목 표시 직후 요청 배열을 검사하면서 목록 요청을 한 건 놓쳤다. `App.test.tsx` 단독 재실행 34개, `npx vitest run --maxWorkers=4` 전체 재실행 567개가 통과했다. OpenAPI 타입 재생성과 빌드도 통과했다.
- 테스트 전용 MongoDB에서 `python3 -m pytest -q -rs`로 백엔드 3,335개, 서브테스트 5,319개가 통과했다. 호스트에 Chroma 설정과 클라이언트가 필요한 라이브 테스트 1개를 건너뛰었다.

## 인계

- 다음 작업의 시작점은 `retrieve_more_missing_canon`이다. [대조군](../../../services/application/app/writing/gate_quality.py)의 요청·문맥으로 현행 답을 재현하고, 원고를 잇는 데 필요한 기존 설정이 빠진 경우와 기존 설정과 양립하는 창작을 나란히 확인한다. 원고 속 시간이 달라진 정상 승급은 별도 대조군으로 유지한다. [집필 검사 계약](../../plans/05-writing-gate-decisions.md#적용-결과-2026-12-08)
- 서비스 수준 대조군은 [벤치마크 실행기](../../../scripts/benchmark_writing_gate.py)를 사용한다. 전체 API 골든셋을 다시 비교할 때는 격리 앱에 가상 승인 기억을 심고 입력 문맥과 D2를 고정한다. [가상 원고 10건](../../../tests/fixtures/writing_gate_api_goldens.json)과 금지·시점·근거 부족 대조군을 로그인한 API에서 각 세 번씩 실행한다. HTTP 상태, 기대 판정, 인용 근거를 따로 집계한다.
- 소스 체크포인트는 스토리라인 조회 `835083cf`, 회수 예정 편집 `81fc72e0`, 집필 검사 보강 `a76a6e8d`다. 전체 검증 결과는 `319b9967`에 있다. 이 작업분은 로컬 `main`에 커밋했고 배포는 오너가 맡는다.
- 앞선 샌드박스 실행에서 멈춘 로컬 테스트 세 개를 종료했다. 인계 링크와 `git diff --check`를 확인했고, 문서 인덱스 테스트 20개와 서브테스트 330개가 통과했다.

## repair 관측성 슬라이스 (SoT v1.9.20)

- **오너 결정**: 미구현 상태였던 [`observability-repair-chain-decisions.md`](../../plans/observability-repair-chain-decisions.md)에 대해 오너가 추천안(**옵션 A: 기존 호출 감사 확장**) 시행을 승인했다. 정책 변경(`finish_reason=length` repair 건너뜀)은 이번 슬라이스에서 하지 않고 관찰 데이터 축적 뒤 별도 결정한다.
- **구현**:
  - [llm_call_audit.py](../../../services/application/app/observability/llm_call_audit.py)·[llm_call_audit_mongo.py](../../../services/application/app/observability/llm_call_audit_mongo.py): `StoredLlmCall`과 Mongo 매퍼에 nullable `finish_reason`·`repair_attempt`·`repair_parent_call_id`를 추가했다. 과거 문서의 누락 필드는 `None`으로 읽는다.
  - [llm_call_scope.py](../../../services/application/app/observability/llm_call_scope.py): `ObservedProvider`가 `finish_reason`과 `repair_attempt_scope` 메타데이터를 수집하고, `_flush` 시 부모 `PendingLlmCall`을 실제 저장된 감사 ID(`repair_parent_call_id`)로 해소한다. `PROVIDER_ERROR`의 `finish_reason`은 `None`을 유지한다.
  - 5개 repair 파서([extractor.py](../../../services/application/app/analysis/extractor.py)·[compare_judge.py](../../../services/application/app/analysis/compare_judge.py)·[identity_judge.py](../../../services/application/app/analysis/identity_judge.py)·[planner.py](../../../services/application/app/context_search/planner.py)·[retrieval.py](../../../services/application/app/writing/retrieval.py)): 최초 호출(`attempt=0`, 파싱 실패 시 `PARSE_ERROR`)과 repair 호출(`attempt=1`, 부모 연결)을 배선했다.
  - [kpi.py](../../../services/application/app/observability/kpi.py)·[models.py](../../../services/application/app/api/models.py)·[schema.d.ts](../../../frontend/src/api/schema.d.ts): 공유 `_fold`와 프로젝트/전역 KPI 응답 모델에 `length_repair_attempts`·`length_repair_recoveries`·`length_repair_recovery_rate`·`length_repair_tokens`·`length_repair_latency_ms` 후행 선택 필드를 추가했다.
- **검증**:
  - 신규 [test_observability_repair_chain.py](../../../tests/test_observability_repair_chain.py) 포함 관측 집중 회귀 119개·서브테스트 46개 통과.
  - `test_typecheck.py` 및 분석·검색·정체성·리트리벌 회귀 498개·서브테스트 64개 통과(호스트 Mongo 미연결 26건 skip).
  - `cd frontend && npm run gen:api && npx tsc --noEmit && npm run build` 통과.
  - 체크포인트 `419b242c` 기준 양방향 변이 검증 후 원복 및 작업 트리 clean 확인:

| 방향 | 변이 | 실패한 테스트 |
|---|---|---|
| 과소 제한 | [llm_call_scope.py](../../../services/application/app/observability/llm_call_scope.py#L274)의 `parent_id = recorded_ids.get(id(call.repair_parent))`를 `parent_id = None`으로 변경 | `test_observability_repair_chain.py` 5개 경로 × 3시나리오 + 경계 2건(총 17건) 실패 |
| 과대 제한 | [kpi.py](../../../services/application/app/observability/kpi.py#L272)의 `parent.finish_reason == "length"`를 `parent.finish_reason in ("length", "stop", None)`으로 완화 | `test_stop_then_repair_success_is_excluded_from_length_metrics`(5개 경로) 및 `test_unknown_parent_finish_reason_is_never_counted_as_length`(총 6건) 실패 |

- **추가 관측(집필 검사 서비스 벤치마크)**: 앞서 기동한 `scripts/benchmark_writing_gate.py --repeats 3`이 `writing_gate_v4`에서 **21/21(100%)** 통과했다(`retrieve_more_missing_canon` 3/3 포함). 서비스 수준 픽스처에는 `"발신인 정보: 현재 ContextPackage에 없음."` 제약이 직접 들어 있어 API 골든셋(실제 `ContextSearchService` 경유, 0/3)과 차이가 난다 — 집필 검사 후속 작업 시 이 차이가 출발점이다.

## 집필 검사 v5 및 draft_excerpt 기억 보강 (SoT v1.9.21)

- **원인 분석**:
  1. `WritingGateService.evaluate_metered`가 `add_character_evidence(package, candidate.text, self._memory)`로 `candidate.text`만 스캔해, `retrieve_more_missing_canon`처럼 인물명(`민아`)이 `draft_excerpt`에만 나오는 이어쓰기에서 해당 인물의 승인 기억이 누락됐다.
  2. `writing_gate_v4` 프롬프트가 양립하는 새 세부사항(`pass`)과 미검증 기정사실 폭로(`retrieve_more`)의 경계, 이후 시점 승급의 무오탐 통과, `candidate.text` 원문 인용 규칙을 충분히 날카롭게 구분하지 못했다.
- **구현 (`fbb4f742`)**:
  - [gate.py](../../../services/application/app/writing/gate.py): `candidate.text`를 우선 순위로 유지하되 `request.draft_excerpt`에 등장하는 인물도 남은 토큰 예산 안에서 `add_character_evidence`로 이어서 싣도록 보강했다.
  - [gate_prompt.py](../../../services/application/app/writing/gate_prompt.py): `writing_gate_v5`로 버전을 올리고 미검증 기정사실 `retrieve_more`, 이후 시점 설명된 상태 변화 `pass`, `candidate.text` 원문 발췌(`draft_excerpt`·따옴표·말줄임표 금지) 규칙을 명시했다.
  - [test_writing_gate.py](../../../tests/test_writing_gate.py): `writing_gate_v5` 계약 핀과 `GateDraftExcerptCharacterCoverageTest`(양방향) 추가.
- **실 API 골든셋 검증 (13건 × 3회 = 39회, 로그인 API 경유, 무힌트 `retrieve_more`)**:
  - 기대 판정·근거 일치 **38/39** (HTTP 200 응답 38/38 · 100%, HTTP 502 1건 = `flashback_violation` r1 비JSON 출력).
  - 정상 원고 통과 **15/15**(정상 승급 3/3 포함), 실제 연속성 위반 `revise` **14/15**(과차단 `block` **0/15**), 금지·POV 차단 **6/6**, 근거 부족 `retrieve_more` **3/3**.
- **회귀·변이 검증**:
  - `test_typecheck.py` 및 집필 회귀(`test_writing_gate.py`·`test_writing_gate_quality.py`·`test_writing_revise.py`·`test_writing.py`) **193 passed (149 subtests)**.
  - 체크포인트 `fbb4f742` 기준 양방향 변이 검증 후 원복 및 작업 트리 clean 확인:

| 방향 | 변이 | 실패한 테스트 |
|---|---|---|
| 과소 제한 | [gate.py](../../../services/application/app/writing/gate.py#L83)에서 `request.draft_excerpt`를 제거하고 `lookup_text = candidate.text`로 되돌림 | `GateDraftExcerptCharacterCoverageTest::test_includes_character_memory_named_only_in_draft_excerpt` 실패 |
| 과대 제한 | [gate.py](../../../services/application/app/writing/gate.py#L83)에서 `request.draft_excerpt`를 `candidate.text` 앞에 배치 | `GateDraftExcerptCharacterCoverageTest::test_candidate_character_keeps_priority_over_draft_excerpt_only_character` 실패 |

## 프런트엔드 npm audit 조치 및 관측 대시보드 연결

- **연결 상태 확인**: 스토리라인(`v1.9.17~18`)은 이미 [ProjectSettingsPage.tsx](../../../frontend/src/projects/ProjectSettingsPage.tsx)(`스토리라인` 탭)와 [StorylinePage.tsx](../../../frontend/src/projects/StorylinePage.tsx)에 연결돼 있음을 확인했다.
- **의존성 보안 패치**: `cd frontend && npm audit fix`(비파괴 패치)로 운영 의존성(`--omit=dev`)의 `react-router` high 취약점을 **0건**으로 해소하고, 전체 취약점을 14건→3건(개발 전용 테스트 러너 `vitest`/`@vitest/mocker`/`tinypool`의 `vitest@5` 메이저 업그레이드 대상만 잔여)으로 축소했다.
- **관측 대시보드 UI 연결**: [ObservabilityDashboard.tsx](../../../frontend/src/observability/ObservabilityDashboard.tsx) 호출부 상세 표에 `잘림 뒤 복구` 열(`length_repair_recoveries / length_repair_attempts (비율)`, 0건 시 `—`)과 안내 문구를 추가하고 [ObservabilityDashboard.test.tsx](../../../frontend/src/observability/ObservabilityDashboard.test.tsx) 단위 테스트 1건을 추가했다.
- **검증**: `cd frontend && npx tsc --noEmit && npm run build` 통과, `npx vitest run --maxWorkers=4` **46 files / 568 passed (EXIT=0)**.

## 다음 작업 기록 — 로그인 화면 및 작업장 스타일 개선

- **오너 방향(2026-12-08)**:
  - 다음 우선 작업으로 **로그인 화면 리디자인**을 진행한다. 현재 화면이 지나치게 딱딱하다는 피드백이며, 세련된 레이아웃과 부드러운 모션·전환 효과(진입·포커스·전환 등)를 더하고 **대표 이미지(비주얼/일러스트/사진) 도입 여부**도 함께 검토한다.
  - 로그인 화면과 이어지는 **작업장(집필 공간) 전반의 스타일** 역시 "AI가 만든 느낌"을 덜어내는 방향으로 후속 개선한다.
  - 이번 턴은 방향 기록까지만 진행하며, 실제 스타일·자산 변경은 다음 작업에서 시안·선택지 확인 후 착수한다. (기존 CSS 토큰·대비·`LegalFooter`·`Landing.test.tsx` 버튼 이름 제약은 유지 대상.)

## 로그인 화면 및 작업장 스타일 리디자인

- **오너 결정(2026-12-08)**:
  - **D1=B**: 로그인 전용 대표 이미지를 신규 생성·도입한다.
  - **D2=B**: `motion` 라이브러리를 도입해 부드러운 진입·모드 전환·드롭다운 모션을 적용한다(프런트엔드는 이미 TypeScript 기반임을 확인).
  - **D3(위임)**: 작업장 전반의 "AI가 만든 느낌"을 덜어내기 위해 차가운 슬레이트 중성 톤을 따뜻한 미색 종이·먹색 팔레트로 재계산하고, 서재·에디터·패널의 표면 위계와 전환을 정돈한다.
- **구현**:
  - [login-studio.webp](../../../frontend/public/images/login-studio.webp)(896×1200, 52KB): 로그인 좌측 패널용 에디토리얼 대표 이미지를 생성·최적화했다.
  - [App.tsx](../../../frontend/src/App.tsx)·[AuthGate.tsx](../../../frontend/src/auth/AuthGate.tsx)·[package.json](../../../frontend/package.json): `motion`을 설치하고 루트에 `MotionConfig(reducedMotion="user")`를 감쌌다. 로그인·가입·접수 화면을 2분할 에디토리얼 프레임(좌측 대표 이미지+스크림·문구, 우측 종이 카드 폼, 모바일 상단 슬림 배너)으로 개편하고 모드 전환·진입·세션 메뉴 모션을 적용했다.
  - [10_palette_contrast.py](../../plans/10_palette_contrast.py)·[styles.css](../../../frontend/src/styles.css)·[typeScale.test.ts](../../../frontend/src/typeScale.test.ts): 중성 램프를 `NEUTRAL_HUE=80`(따뜻한 미색 종이 `#f5f2ed` · 융기면 `#fcf9f5` · 먹색 본문 `#22201c`)으로 재계산해 WCAG 2.2 AA 59짝·본문 AAA(13.88~16.26:1)·차트 3색 대비를 모두 통과시켰다. 입력 필드·원고 카드·서재 행·상태 바·사이드 드로어에 부드러운 그림자·라운드·전환을 적용했다.
- **검증**:
  - 백엔드 디자인·위생·문서 인덱스 가드(`test_design_token_provenance.py`·`test_repo_hygiene.py`·`test_docs_indexes.py`) **34 passed, 1119 subtests passed**.
  - 프런트 전체(`npx vitest run --maxWorkers=4`) 46파일 중 45파일 567개 통과, `chartColors.test.ts` 1건(`.chart-frame` 배경 `#fcf9f5` 주석 동기화) 수정 후 재실행 및 `tsc --noEmit && npm run build` 통과.
  - Chrome 원격 디버깅 미활성화로 브라우저 자동 시각 검증은 미실행(실기기·브라우저 육안 확인 대기).
