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

## Issues found

- **이월은 일어나지 않는다**(원인 ②). 코드 주석과 `RunBudgetTest::test_a_fresh_budget_picks_up_the_deferred_pairs` 는 *같은 focal 을 다시 돌릴 때*만 참인 이월을 계약처럼 적었는데, runner 는 새 후보만 focal 로 돈다. 이번 슬라이스는 넘침을 줄였을 뿐 고치지 않았다 — 브리프 Follow-up 에 트리거와 함께 남겼고 HANDOFF 해당 줄을 바로잡았다.
- **판정 1건 50~70초는 제공자 상태**(첫 시도 30~40초 대기 후 `provider_unavailable`). 게이트웨이 폴백 정책 결정이라 손대지 않았다.
- **`docker-compose.test.yml` 은 본 스택과 같은 compose 프로젝트 이름**이다 — `up -d test-mongo` 는 안전하지만 `down` 은 본 스택까지 내린다. 코퍼스 실행 중이라 `down` 하지 않았다.

## Next steps

- 30화 종료 후 같은 원고로 **새 이미지(v1.9.3)에서 새 프로젝트**를 돌려 비교: 화당 판정 수가 상한에서 떨어지는지, 떡밥 그룹이 생기는지, `나`·`인물A(주인공)` 갈래가 사라지는지.
- 그때도 run 당 판정이 상한에 붙으면 이월 큐(브리프 Follow-up)를 연다.
