# 2026-12-05 작업 로그

## Goals

- 오너가 가져온 실연재 웹소설(작품명 기록 금지, 테스트 전용)로 저장→분석→검토함 흐름을 관통해, 실제 글에서 분석·떡밥 정리가 되는지 본다.
- 100화 단위에서 "AI 가 인물·떡밥 정리를 못 해 무한히 쌓이는가"를 볼 수 있는 계측을 만든다 → 오너 조정으로 **30화까지**.
- 관측에서 나온 결함 중 보강 가능한 것을 보강한다(오너: *"돌리는 건 그대로 하고, 그 사이에 보강할 수 있는 부분들 보강해보자"*).

## User Decisions and Rationale

- **실연재 원고는 테스트에만 쓰고 작품을 기록하지 않는다.** 저장소에는 "실연재 웹소설 코퍼스"로만 적는다. 결과 JSON·로그는 세션 scratchpad 에만 있다.
- **로컬 내부 테스트의 계정 생성은 묻지 않는다** — 오너: *"내부 테스트인데 뭘 계정생성에 그렇게 퍼미션을 받냐. 내 허락받지 말고 계속 해."* 테스트 계정 `corpus_tester`(관리자, quota 무제한 정책 행)는 무작위 비밀번호로 만들어 scratchpad 에만 두었다.
- **10화 → 100화 → 30화.** 오너가 10화는 짧다며 100화를 제안했고, 화당 ~22분(100화 ≈ 35시간+)을 보고한 뒤 30화로 정했다.
- **"DB 인덱싱 방식을 차용해 줄일 수 없나"** — 오너 질문이 결정 1 의 A(그룹 대표 규칙)로 이어졌다. 그룹을 군집 인덱스처럼 보고 대표와만 비교한다.
- **"같은 사람인데 함께 못 묶이면 안 되지"** — 결정 2 의 A(추출 프롬프트 v9 + 기존 인물 이름)로 이어졌다.
- 두 결정 모두 브리프 추천대로 진행했다(기억: 추천이 있으면 실행). 브리프: `docs/plans/identity-judging-fanout-and-name-drift-decisions.md`.
- **30화 분석 후 제안 4개 중 1·3·4 승인**(오너: *"1,3,4 바로 진행하면 될꺼같아"*) — ① 이름 공백 무시, ③ 떡밥 장기/단기 구분, ④ 떡밥 회수 상태. ② 사건 판정 제한은 v1.9.3 비교 실행 결과를 보고 정하기로 보류.
- **장기/단기는 AI 가 틀릴 수 있다** — 오너 우려. 그래서 horizon 은 닫힌 값의 *참고 표시*로만 두고, 길이의 사실값은 "열린 회차 → 회수 회차" 간격으로 나중에 계산할 수 있게 회수를 정체성 그룹 relation 으로 남겼다. 오너의 타임라인(이력서식 시간 배치, 고쳐서 계획표로 쓰기) 구상은 별도 슬라이스 — Next steps.
- **② 사건 판정 제한도 바로 진행**(오너: *"사건 판정 제한(2번)도 지금 바로 진행해줘 그리고 테스트 또 해봐… 12시간 정도… 테스트 할 수 있는 것들 테스트하고, 보강할 것들 보강해줘"*). 비교 실행 11화 수치(사건 76쌍 중 same 1)를 근거로 브리프 결정 3 추천 A(사건은 최근접 1개).
- **커밋된 기록에서도 인물 이름을 지운다**(오너: *"커밋된 기록까지 인물 이름 다 지워줘"*, *"reflog도 지워줘"*). push 전 7커밋을 `git filter-repo --replace-text` 로 다시 쓰고(인물A·B·C, 공백 예시는 홍길동), reflog 만료 + `gc --prune=now`. 이 로그의 해시는 다시 쓴 뒤 값이다.

## Completed work

### 1. 실연재 코퍼스 관통 (로컬 스택)

- 돌던 스택이 2026-09-14 이미지라 `analysis_run_worker`·`identity_group_approval_worker` 가 없었다 → `docker compose build && up -d` 로 HEAD(a4b26a1) 재빌드.
- scratchpad 드라이버(stdlib, 저장소 밖): 장 1개 아래 화마다 장면을 만들고 `POST …/finalize` → `GET …/run` 폴링 → 화마다 검토함 크기·타입별 개수·그룹 수 기록. 세션 쿠키가 `Secure` 라 urllib 쿠키 저장소가 버린다 — `scripts/script_auth.py` 와 같은 이유로 헤더에 직접 싣는다.
- 13화 시점 관측(브리프 §관측 표와 동일):
  - 화당 추출 1건(~100초) + 판정 **20건 안팎 고정** — 로그형이 아니라 상한에 붙은 평평한 형태.
  - 판정 1건 ~350토큰에 50~70초. 게이트웨이 로그: 6시간 280요청에 실패 시도 572회, 요청마다 첫 시도가 30~40초 뒤 `provider_unavailable`. `finish_reason=length` 빈 응답 17건.
  - 인물 `인물A` 후보 21개가 한 그룹(정상), 그러나 같은 주인공이 `주인공`(1~2화)·`나`(7화)·`인물A(주인공)`(12화) 갈래로 따로 남음.
  - 떡밥 15개 — 질문 품질은 좋다(원문 근거 있고 떡밥다움). 그룹 0, 판정 6쌍뿐.
  - `contradicted` 그룹 3개 — 표본 전부 판정 잡음(원작의 "털빛"을 판정기가 동물 털로 읽음).

### 2. 정체성 판정 그룹 대표 규칙 (SoT v1.9.3 계약 ①)

- `services/application/app/analysis/identity_judging.py` `judge_candidate`: 새 판정 직전에 상대의 그룹을 보고, focal 과 같은 그룹이거나 이번 focal 에서 이미 대표를 본 그룹이면 건너뛴다. 저장된 relation 이 있으면 규칙 밖(재사용).
- 테스트: `tests/test_identity_judging.py::GroupRepresentativeTest` 4셀 신설. 기존 셀 수정 3 —
  - `TransitivityContradictionTest::test_different_after_same_marks_group_contradicted`: 그룹 내부 A≠C 를 새로 판정하는 시나리오가 이제 불가능(의도된 변화)이라, 규칙 이전에 저장된 A≠C 를 재사용 경로로 도착시키는 형태로 바꿨다. 모순 표시 경로 자체는 계속 잠근다 + A-C 새 판정이 없음을 단정.
  - `tests/test_identity_judge_runner_wiring.py::FanOutCapTest`: 항상-same 판정기면 6판정에서 끝나 상한이 안 걸린다 → `_AlwaysDifferentJudge` 로 바꿔 21쌍 팬아웃을 유지(상한 20 리터럴 핀 무변).
  - `AuditRowsTest::test_each_judged_pair_leaves_exactly_one_record`: 3후보 전부 same → 판정 3→**2**(c2-c3 은 이미 한 그룹).

### 3. 추출 프롬프트 v9 + 기존 인물 이름 (SoT v1.9.3 계약 ②)

- `analysis/prompt_templates.py`: v8 을 `ANALYSIS_EXTRACT_PROMPT_VERSION_V8`/`TEMPLATE_V8` 동결본으로(다이제스트 `cb041f…` 무변 확인), v9 현행. `seed_analysis_extract_v9` 신설, `main.py` 두 시드 경로에 추가.
- `analysis/models.py` `SnapshotText.known_character_names: tuple[str, ...] = ()`.
- `analysis/prompt_builder.py`: 비어 있지 않을 때만 `known_character_names` 를 `source_ref_catalog` 앞에 싣는다.
- `analysis/runner.py`: 선택 seam `KnownCharacterNames` + 생성자 인자 `known_character_names`. 추출 직전 스냅숏에 부착.
- `analysis/known_names.py` 신설 `ProjectKnownCharacterNames`: needs_review 인물 후보 + canonical 인물 기억, `normalize_name` 키로 합쳐 빈도순, 표기는 최다 사용형, 상한 40.
- `main.py` `_default_analysis_runner(memory=…)` → `create_app` 이 `memory` 를 넘긴다(분석 워커는 `create_app` 을 빌리므로 한 곳).
- 테스트: `tests/test_analysis_known_names.py` 6셀(조립 배선 1 포함), `test_analysis_prompt_builder.py` +2, `test_analysis_runner.py` +2, `test_prompt_templates.py` v9 핀·동결·재시드 갱신, 시드 호출 v8→v9(`test_analysis_extractor_schema.py`·`test_llm_call_scope.py`).

### 4. 검증

- backend 전수 **3212 passed / 1 skipped / 4497 subtests**(`python3 -m pytest -q`, test-mongo). 첫 전수에서 `tests/test_docs_indexes.py` 가 새 브리프의 색인 누락·문서 수 주장(147→148, 브리프 124→125)·README 의 SoT 버전 칸(v1.9.2→v1.9.3)을 잡아 고쳤다.
- frontend 무변(HTTP 계약·operation 무변) — 프론트 전수는 돌리지 않았다.
- **배포 반영은 아직이다** — 돌고 있는 로컬 스택은 30화 코퍼스 실행 때문에 재빌드하지 않았다.

### 5. 30화 데이터 분석 (구 이미지, v1.9.2)

- 근거 정확도는 좋다. 착각물 특성("남들은 오해한다")은 인물 관찰에선 잡히나 떡밥 질문에선 잘 안 잡힌다.
- 검토함은 화당 6~7개씩 늘어 30화에 202개. 떡밥은 회수 기록 없이 쌓이기만 했다.
- 사건 판정은 낭비가 크다(112쌍 중 different 100, same 정밀도 ~50%) — 제안 ②, 보류.
- `contradicted` 표시는 잡음, confidence 값은 신호가 없다.
- 같은 인물이 이름 띄어쓰기 차이로 두 그룹이 됐다 → ①.

### 6. 이름 공백 무시 · 떡밥 horizon · 떡밥 회수 (SoT v1.9.4)

- ① `memory/scope.py` `normalize_name`: `"".join(name.split()).casefold()`. `analysis/compare.py` 는 저장된 `entry.scope` 대신 `derive_scope(entry.memory_type, entry.payload)` 로 비교 — 공백 포함 scope_id 로 이미 저장된 정본도 맞는다(`test_canonical_stored_under_the_old_spaced_scope_still_matches`). 직렬화 scope_id 리터럴 테스트 2곳 갱신(프론트는 scope_id 를 그리지 않음 확인).
- ③ `analysis/schema.py`: open_question 선택 필드 `horizon`·`answer`, `_ENUM_FIELDS` 로 horizon 을 `long|short` 로 닫음.
- ④
  - `analysis/open_questions.py` 신설 `ProjectOpenQuestions`: needs_review 떡밥 중 답이 없고, 답을 가진 후보와 같은 (closed 아닌) 그룹도 아닌 것, 최근순 상한 30.
  - `models.py` `SnapshotText.open_questions`, `prompt_builder.py` 가 비어 있지 않을 때만 `open_questions`(`question_index`·`question`)를 싣는다.
  - `prompt_templates.py`: v9 동결, v10 현행(horizon·answer·resolves 안내). `main.py` 두 시드 경로에 v10.
  - `extractor.py`: `resolves` 를 떼어 `AnalysisCandidateDraft.resolves_candidate_id` 로. repair 경로는 목록을 안 넘기므로 회수를 버린다(한계).
  - `identity_judging.py` `link_resolution`: 두 후보가 같은 프로젝트·needs_review·떡밥일 때만 같은 그룹 + `same` relation(source `extractor_resolution`), 멱등. `runner.py` 가 판정 예산 루프 전에 부른다.
  - `main.py` `_default_analysis_runner` 가 그룹 저장소가 있을 때 `ProjectOpenQuestions` 를 배선.
- 프론트: `memoryPresentation.ts` 에 라벨(`떡밥 길이`·`회수된 답`)과 `payloadValueText`(horizon 값만 번역). 검토함·검토 상세·작업공간 패널·작품 기억 표시가 이를 쓰고, 편집 폼 초기값은 원래 값 그대로. `ReviewInbox.tsx` 의 쓰이지 않게 된 `renderPayloadValue` 제거.
- 테스트: `tests/test_open_question_threads.py` 19셀 신설, `test_analysis_runner.py` +1, `test_prompt_templates.py` v10 핀, 시드 호출 v9→v10, `frontend/src/projects/memoryPresentation.test.ts` 5셀.
- 검증: frontend `tsc -b` 통과 · vitest **45 files / 553 passed**. backend 전수 **3235 passed / 1 skipped / 4509 subtests**(문서 갱신 전 시작, 갱신 후 `test_docs_indexes.py` 재실행 20 passed).
- 배포·로컬 스택 반영은 아직이다(v1.9.3 비교 실행 중이라 재빌드하지 않음).

### 7. 사건 판정은 최근접 1개 (SoT v1.9.5)

- 비교 실행(v1.9.3 이미지) 11화: 화당 평균 ~13.9분(이전 ~22.7분), 판정 157건 = 인물 34 · 사건 76(same 1) · 떡밥 40(전부 different — 표본을 읽어 보니 실제로 서로 다른 질문이라 판정은 맞다), `나`·`주인공` 이름 갈래 0.
- `analysis/candidate_shortlist.py` `EVENT_CANDIDATE_SHORTLIST_LIMIT = 1`, 사건 focal 이면 `min(K, 1)`.
- 테스트 `tests/test_candidate_shortlist.py`: `EventFanOutTest` 2셀 신설. K≥2 일반 계약을 보던 기존 2셀(`test_preserves_vector_neighbour_order`·`test_limit_caps_the_shortlist_and_asks_for_one_spare`)은 떡밥 후보로 옮겼다(사건은 이제 K=1 이라 그 계약을 못 본다). fixture payload 를 타입별로.

### 8. 보강 — 답의 정본 보존 · repair · 판정 근거 언어 (SoT v1.9.6)

오너가 자는 동안(*"보강할 것들 보강해줘"*) 찾은 것들. 모두 v1.9.4·v1.9.5 의 직접 귀결이다.

- **회수된 떡밥 그룹 승인에서 답이 사라질 수 있었다.** 그룹 승인은 첫 멤버를 정본으로 올리고 나머지를 compare judge 에 넣는다. 답을 가진 멤버가 `add_evidence`/`no_change` 로 판정되면 답이 정본에 안 오르고, 답 있는 정본을 답 없는 멤버의 `update` 가 덮으면 답이 지워진다. `identity_group_review.py` 에 `_brings_an_answer`(판정 없이 update)·`_keep_the_answer`(update→add_evidence). 테스트 `tests/test_identity_group_approve.py::AnsweredThreadApprovalTest` 4셀, fixture 에 `candidate_type` 인자.
- **추출 repair 가 v9·v10 입력을 버렸다.** repair 요청은 원문·카탈로그만 다시 실어 이름 목록과 떡밥 목록이 빠졌다(감사상 repair 는 42회 추출 중 0~1회로 드물다). `extractor.py` `_repair_request` 가 두 키를 있는 경우에만 복사, `_repair_once` 가 순번 열을 받아 푼다. 테스트 `tests/test_open_question_threads.py::RepairKeepsTheThreadsTest` 3셀.
- **판정 근거에 영어 수리 설명.** 비교 실행 떡밥 판정 40건 중 2건의 근거가 "The invalid output included extraneous fields…"·"The original output was cut off…" 였다 — repair 시스템 프롬프트가 rationale 을 "non-empty string" 으로만 요구했다. 정체성·비교 판정기 둘 다 같은 줄이라 함께 고쳤다(패턴 스윕: 추출 repair 는 이미 한국어 지시, planner 는 rationale 없음). 테스트 `tests/test_analysis_compare_judge.py::RepairRationaleLanguageTest`.
- **작품 기억 목록의 회수 표시.** `memoryBody` 가 답 있는 떡밥에 `회수됨 — {답}`. vitest 3셀.
- 검증: backend 전수 **3245 passed / 1 skipped / 4511 subtests** · frontend vitest **556 passed** · `tsc -b` 통과(순차 실행).
- 확인만 하고 손대지 않은 것: 승인된 정본은 같은 `validate_candidate_payload` 를 써서 `horizon`·`answer` 를 받는다(문제 없음). 비교 실행 run 10회 중 4회가 판정 상한 20(감사 행 21·22 는 repair 포함)에 닿았다 — 이월 큐는 v1.9.5 실행 수치를 보고 정한다.

### 9. 코퍼스 재실행 — v1.9.3 1~20화 · v1.9.6 1~30화 (2026-12-05~06)

- 12시간 창 안에 둘을 넣으려고 v1.9.3 비교 실행은 **20화에서 멈췄다**(남은 분석 요청 1건을 닫음). v1.9.6 은 깨끗한 HEAD(`a3060d0b`)로 재빌드해 새 프로젝트 1~30화, 실패 0.

| 항목 | 이전(v1.9.2) | v1.9.3 | v1.9.6 |
|---|---|---|---|
| 화당 평균 (2~20화) | 20.8분 | 15.6분 | **10.4분** (2~30화 10.2분) |
| run 당 판정 행 | 상한 20 에 붙음 | 10 run 중 4 회 20 이상 | 최대 18, **상한 도달 0/29** |
| 검토함 20화 / 30화 | 140 / 202 | 141 / — | 140 / 205 |
| 이름 갈래 `나`·`주인공`·괄호 | 4 | 0 | 1 (`주인공`, 2·3·7화 — 이름이 드러나기 전) |
| 사건 판정 different | 100 (30화) | 153 (20화) | 54 (30화) · same 9 |
| 떡밥 그룹 | 0 | 2 | 3 (전부 회수 연결) |

- **회수 연결이 실제로 붙었다.** 떡밥 17개 중 답 4개, 그중 3개가 `extractor_resolution` 으로 원래 떡밥과 묶였다(1→2화, 8→22화, 19→20화). 셋 다 질문·답이 원문과 맞다. 나머지 1개는 같은 화에서 묻고 답한 떡밥.
- **horizon 은 셋 중 하나만 맞았다** — 1→2화에 풀린 떡밥을 `long`, 14화 뒤에 풀린 떡밥을 `short` 로 붙였다. 오너 우려("AI 가 장기/단기를 정확히 판단 못 할 수 있다")가 데이터로 확인됐다 — 길이는 회수 간격으로 계산하는 것이 맞다(타임라인 Next steps).
- **사건 same 9건은 대부분 인접 화에 걸친 같은 일**(3→4화 연행, 22→23화 재검사 등). 최근접 1개로 줄여도 중복은 잡힌다.
- **인물 그룹 contradicted 2개는 판정기 오독**이었다: 같은 주인공의 정체 관찰을 다른 특성(취향·장비·과거)과 비교하며 "동일 인물을 가리키고 있으나 다른 특성이라 다르다"로 판정했다 — §10.

### 10. 정체성 판정 프롬프트 v3 (SoT v1.9.7, 2026-12-06)

- §9 의 contradicted 원인. v2 는 인물 관찰의 판정 대상이 관찰 내용이 아니라 사람이라는 것을 말하지 않았다. `identity_judge.py` v2 동결 + v3 현행(타입별 "같다" 정의), 시드는 v1·v2·v3 순.
- 테스트 `tests/test_prompt_templates.py`: v2 다이제스트 핀(`_IMMUTABLE_JUDGE_DIGESTS`), 현행 버전 리터럴 v3, `test_identity_v3_judges_the_person_not_the_observation`, 재시드 셀이 v2 재생도 단정.
- **실측(스테이징 아닌 로컬 스택, 실 게이트웨이)**: v1.9.6 코퍼스 프로젝트의 판정 쌍 70개(인물 different 11·uncertain 6 전부 + same 12, 사건 same 9 전부 + different 12, 떡밥 different 15)를 v3 본문으로 다시 판정. 스크립트는 scratchpad(저장소 밖), 컨테이너 안에서 실행.

| 타입 · v2 판정 | v3 결과 |
|---|---|
| 인물 different 11 | same 9 · different 1(정체에 대한 두 관찰을 양립 불가로 봄) · 파싱 실패 1 |
| 인물 uncertain 6 | same 6 |
| 인물 same 12 | same 11 · 파싱 실패 1 |
| 사건 same 9 | same 5 · different 4(합의→실행, 방문→요청→거래, 탈출 시도→추격 제압 — 다음 단계) |
| 사건 different 12 · 떡밥 different 15 | 전부 유지 |

- 파싱 실패 2건(비-JSON 응답)은 운영 경로라면 repair 1회가 받는다. 프로브는 repair 없이 1회만 불렀다.

## Mutation testing

체크포인트 커밋 뒤 변이 → `git checkout -- services` 복구 → `git status --short` 빈 것 확인.

| # | 변이 | 위치 | 실패한 셀 |
|---|---|---|---|
| 1 | 대표 규칙의 `continue` → `pass`(규칙 무력화, under-strict) | `identity_judging.py` `judge_candidate` | `GroupRepresentativeTest` 4셀 전부 · `AuditRowsTest::test_each_judged_pair_leaves_exactly_one_record` |
| 2 | 그룹 없는 상대도 새 판정 없이 건너뜀(over-strict) | 같은 자리 앞에 `if relation is None and other_group is None: continue` | `ShortlistTest` 2 · `JudgementApplicationTest` 7 · `RunBudgetTest::test_a_fresh_budget_picks_up_the_deferred_pairs` 외 다수 |
| 3 | `create_app` 에서 `memory=memory` 제거 | `main.py` `_default_analysis_runner(...)` 호출 | `DeployedAssemblyWiresTheNamesTest::test_the_worker_runner_carries_the_names_provider` |
| 4 | builder 가 이름을 싣지 않음(`if False`) | `prompt_builder.py` | `test_known_character_names_ride_before_the_catalog` |
| 5 | runner 가 부착하지 않음(`if False`) | `runner.py` `_execute_pending_job` | `test_runner_attaches_known_character_names_for_the_project` |
| 6 | canonical 상태 필터 제거 | `known_names.py` | `test_only_this_project_characters_and_live_entries_count` |

v1.9.4 (체크포인트 `f6118e6` 뒤, 같은 절차):

| # | 변이 | 위치 | 실패한 셀 |
|---|---|---|---|
| 7 | 공백을 하나로 접기만(종전 동작) | `memory/scope.py` `normalize_name` | `test_spacing_inside_a_name_does_not_split_the_identity` 외 |
| 8 | horizon 닫힌 값 검사 제거 | `schema.py` | `OpenQuestionPayloadTest::test_horizon_is_a_closed_pair`(subtest 3) |
| 9 | runner 가 회수를 잇지 않음 | `runner.py` `_judge_candidate_identities` | `test_runner_offers_open_questions_and_links_the_answer` |
| 10 | 답을 가진 그룹을 목록에서 빼지 않음 | `open_questions.py` | `test_answered_threads_are_not_offered_again` |
| 11 | 조립에서 목록 제공자 미배선 | `main.py` | `test_the_worker_runner_carries_the_open_questions_provider` |
| 12 | builder 가 목록을 싣지 않음 | `prompt_builder.py` | `test_open_questions_ride_with_request_local_indexes_only` |
| 13 | 떡밥 아닌 후보의 `resolves` 허용 | `extractor.py` `_split_resolution` | **처음엔 살아남음** — 이후 "answer 없음"으로 우연히 거절됐다. 테스트를 사유까지 잠가(`assertRaisesRegex`) `test_only_open_questions_resolve` 가 잡게 했다 |
| 14 | `answer` 없는 회수 허용 | 같은 함수 | `test_resolution_needs_an_answer` |

v1.9.5 (체크포인트 뒤):

| # | 변이 | 위치 | 실패한 셀 |
|---|---|---|---|
| 15 | 사건 상한 분기 끔(`if False`) | `candidate_shortlist.py` | `EventFanOutTest::test_an_event_gets_only_its_nearest_neighbour` |
| 16 | 상한을 모든 타입에(`if True`) | 같은 자리 | `test_open_questions_keep_the_full_fan_out` · 옮긴 K 일반 계약 2셀 |

v1.9.6 (각 체크포인트 뒤):

| # | 변이 | 위치 | 실패한 셀 |
|---|---|---|---|
| 17 | 답 가진 멤버도 judge 로(`if False`) | `identity_group_review.py` | `test_an_answer_reaches_the_canonical_without_a_judge_call` |
| 18 | update 하향 제거 | 같은 파일 | `test_an_unanswered_update_never_erases_the_answer` |
| 19 | 모든 update 를 add_evidence 로(over-strict) | `_keep_the_answer` | `test_unanswered_questions_follow_the_judge` · `test_an_update_member_replaces_the_canonical_payload` |
| 20 | repair 가 목록을 안 실음 | `extractor.py` `_repair_request` | `test_the_repair_request_carries_names_and_open_questions` |
| 21 | repair 가 순번을 안 풂 | `_repair_once` | `test_a_repaired_answer_still_resolves_its_question` 외 1 |
| 22 | repair 가 없는 키도 만듦(over-strict) | `_repair_request` | `test_a_request_without_lists_repairs_without_them` 외 기존 repair 셀 4 |
| 23·24 | 판정기 repair 프롬프트 rationale 줄 원복(각각) | `identity_judge.py`·`compare_judge.py` | `RepairRationaleLanguageTest`(subtest) |

v1.9.7:

| # | 변이 | 위치 | 실패한 셀 |
|---|---|---|---|
| 25 | v3 의 타입별 안내 블록 삭제 | `identity_judge.py` | `test_identity_v3_judges_the_person_not_the_observation` |
| 26 | 동결 v2 본문에 안내 역수입 | 같은 파일 | 같은 셀 · `test_shipped_judge_template_bodies_are_immutable`(v2 다이제스트 subtest) |

## Issues found

- **이월은 일어나지 않는다**(원인 ②). 코드 주석과 `RunBudgetTest::test_a_fresh_budget_picks_up_the_deferred_pairs` 는 *같은 focal 을 다시 돌릴 때*만 참인 이월을 계약처럼 적었는데, runner 는 새 후보만 focal 로 돈다. 이번 슬라이스는 넘침을 줄였을 뿐 고치지 않았다 — 브리프 Follow-up 에 트리거와 함께 남겼고 HANDOFF 해당 줄을 바로잡았다.
- **판정 1건 50~70초는 제공자 상태**(첫 시도 30~40초 대기 후 `provider_unavailable`). 게이트웨이 폴백 정책 결정이라 손대지 않았다.
- **12화 분석 중 외부 API 가 `provider_unavailable` 을 연달아 냈다**(12:05 UTC~). 게이트웨이가 키를 돌며 재시도 — 오너 지시대로 외부 API 설정은 건드리지 않았다.
- **`docker-compose.test.yml` 은 본 스택과 같은 compose 프로젝트 이름**이다 — `up -d test-mongo` 는 안전하지만 `down` 은 본 스택까지 내린다. 코퍼스 실행 중이라 `down` 하지 않았다.

## Next steps

- 30화 종료 후 같은 원고로 **새 이미지(v1.9.3)에서 새 프로젝트**를 돌려 비교: 화당 판정 수가 상한에서 떨어지는지, 떡밥 그룹이 생기는지, `나`·`인물A(주인공)` 갈래가 사라지는지.
- 그때도 run 당 판정이 상한에 붙으면 이월 큐(브리프 Follow-up)를 연다.
- (2026-12-06 갱신) 판정 상한 도달은 v1.9.6 에서 0/29 — 이월 큐는 지금 필요 없다. 판정 v3 은 프로브 70쌍만 봤으므로 다음 코퍼스 실행에서 contradicted 0 을 확인한다. v1.9.7 검증: backend 전수 **3246 passed / 1 skipped / 4512 subtests**.
- 그 비교 실행은 v1.9.3 이미지다 — v1.9.4(이름 공백·horizon·회수)는 포함되지 않는다. v1.9.4 의 회수 연결이 실제 원고에서 맞게 붙는지는 다음 코퍼스 실행에서 본다.
- 제안 ②(사건 판정 제한)는 비교 11화 시점 수치로 결정·구현했다(§7).
- **타임라인(오너 구상)**: 사건·떡밥을 회차 순으로 배치해 보는 화면, 고쳐서 계획표로 쓰기. 위치는 이미 source_ref → snapshot → 장·장면 순서로 유도 가능하고, 떡밥의 실제 길이는 회수 relation(열린 회차 → 답 회차)으로 계산할 수 있다. 계획용으로 쓰려면 사람이 적는 "회수 예정" 필드가 따로 필요하다 — 저장 위치·편집 권한은 오너 결정 사항이라 별도 브리프로.
- 승인된 정본 떡밥의 회수, repair 경로의 회수 보존은 이번 범위 밖.
