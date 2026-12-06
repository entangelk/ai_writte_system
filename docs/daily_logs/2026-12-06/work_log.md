# 2026-12-06 작업 로그

## Goals

- v1.9.7(정체성 판정 v3)로 실연재 웹소설 코퍼스 1~30화를 다시 돌린다(오너: *"v1.9.7로 30화 다시 돌려줘"*).
- 외부 AI 호출을 뺀 내부 API 속도를 자료가 많아졌을 때 기준에 맞춘다 — DB 인덱스·조회 방식(오너: *"외부 API가 느린건 감안하고 그 속도를 제외한 속도들… DB 인덱싱이라던지 캐싱전략 같은거. 자료들이 많아지면 그 속도"*).

## User Decisions and Rationale

- **속도 목표**: API 속도에 국제표준 수치는 없다. 오너가 말한 "500ns"는 HTTP 왕복 하나도 들어가지 않는 값이라 500ms 로 이해했다. 목표를 업계 관행인 **외부 AI 호출 제외 읽기 p95 200ms·쓰기 p95 500ms** 로 잡고 보고했다. 오너 이의 없음.
- **캐시는 넣지 않았다.** 느린 원인이 DB 왕복 횟수(N+1)와 인덱스였다. 캐시는 무효화 규칙이 새 계약이 되므로, 원인을 없애는 쪽을 먼저 했다.
- **검토함 페이지 나누기 — A 채택, B는 설계만**(오너: *"A로 가고, 흠... B도 금방 차지 않을까? 작업은 A만 B는 설계부터 해보자구"*). B가 금방 찰지에 대한 답: 검토함은 화당 ~7건 늘어 미검토 시 ~140화에 1,000건(B 트리거)이다. 오래 연재하는 작품에서는 실제로 닥친다 → 설계 문서를 지금 써 둔다.
- **검토함 페이지 나누기는 오너 결정으로 올렸다**(오너: *"페이지 나누기 브리프 써줘"*). 응답 계약과 화면이 바뀌기 때문이다. 브리프: `docs/plans/review-inbox-pagination-decisions.md`(Proposed, 추천 A).
- 3화 분석이 외부 공급자 시간 예산 초과로 실패했다. 오너 지시대로 30화가 끝난 뒤 같은 프로젝트에 3화만 다시 넣는다(오너: *"응 그렇게 하고 끝나면 알려줘"*).

## Completed work

### 1. 측정 하니스 (저장소 밖, scratchpad)

- 운영 DB 를 `mongodump` 해 테스트용 Mongo(`test-mongo`, 27020)에 `perf_base` 로 복원했다. 30화 프로젝트를 같은 프로젝트 안에서 20배(장 20 × 30화)로 불리고, 다른 프로젝트 10개와 작품 기억 2,000건을 더해 `perf_scale` 을 만들었다. 결과는 원고 600 · 후보 4,100 · source_refs 115k 다.
- 호스트에서 작업 트리 코드로 uvicorn 을 띄워 그 DB 에 붙이고, 읽기 API 를 각 10~20회 호출해 p50·p95 를 쟀다. Mongo 프로파일러로 요청당 쿼리 수와 실행 계획을 보고, cProfile 로 시간 몫을 봤다.
- 운영 스택(30화 실행 중)은 재빌드하지 않았다. 측정은 모두 `test-mongo` 위에서 했다.

### 2. 원인

- **N+1**: 원고 목록은 원고마다 프로젝트×2·장 목록·원고·버전·job×2 를 조회했다. 검토함은 후보마다 승격 여부, 그룹마다 그룹·멤버, 충돌마다 정본을 조회했다. 600화에서 요청 하나가 Mongo 를 ~4,200~4,800번 왕복했다(왕복 ~0.6ms). JSON 직렬화는 28ms 였다.
- **정렬 키 없는 목록 인덱스**: `find({project_id}).sort(_id)` 류 7곳에서, 플래너가 정렬을 피하려고 `_id` 인덱스를 처음부터 훑었다. 다른 사용자 문서까지 읽었다. 예: 후보 4,100건을 돌려주려 6,736건을 읽었다.
- **버전 조회 COLLSCAN**: `draft_versions.find({draft_id})` 를 받는 인덱스가 없었다(unique 는 `project_id` 선두). 원고마다 컬렉션 전체를 읽었다.
- 검토함 그룹 요약은 그룹마다 relation 전체를 다시 돌았다(그룹 수 × relation 수).
- 검토함 단건은 목록 전체를 만든 뒤 하나를 골랐다.

### 3. 수정 (SoT v1.9.8)

- 인덱스(새 이름으로 추가 — 기존 키를 바꾸면 배포된 DB 에서 이름 충돌로 기동이 막힌다):
  - `draft_versions.versions_by_draft`
  - `projects.projects_by_owner`
  - `drafts.drafts_by_project`(unique 아님 — 위치 unique 는 여전히 OU migration 만 건다)
  - `analysis_candidates.analysis_candidates_by_status`
  - `candidate_identity_groups.candidate_identity_groups_by_project` — `{project_id, _id, candidate_type}`. 계획의 "모든 index 축에 candidate_type 포함" 문장 때문에 꼬리에 뒀다.
  - `review_queue.review_queue_by_project_status_id`
  - `memory_entries.memory_entries_by_project_id`
  - `gate_findings.gate_findings_by_project_status_id`
- 일괄 조회(저장소·서비스, in-memory/Mongo 둘 다):
  - `list_versions_for_drafts`·`latest_draft_versions`
  - `list_jobs_for_snapshots`·`get_job_requests`
  - `list_scenes_by_chapter`
  - `list_promoted_candidate_ids`·`promoted_candidate_ids`
  - `list_project_members`
  - `list_memories_by_ids`·`memories_by_id`
- 라우터(`routers/drafts.py`): 원고·장·장면 목록이 버전·job·장 id 를 한 번에 읽는다. 단건 경로도 같은 헬퍼를 쓴다.
- 검토함(`analysis/review_inbox.py`): 승격·멤버·충돌 정본을 한 번에 읽는다. relation 은 한 바퀴만 돈다. 단건은 자기 충돌만 만든다. 그룹 요약의 판단 규칙(같은 타입·SAME·두 끝 모두 그 그룹의 현재 roster·최신 relation)은 바꾸지 않았다.

### 4. 결과 (p95, 호스트 uvicorn — 절대값은 참고, 전후 비교용)

| 요청 | 30화 전 → 후 | 600화 전 → 후 |
|---|---|---|
| 장 목록 | 58 → 9ms | 1,997 → 75ms |
| 원고 목록 | 90 → 8ms | 2,553 → 37ms |
| 검토함 | 129 → 18ms | 3,116 → 355ms |
| 검토함 단건 | 103 → 16ms | 2,808 → 237ms |
| 작품 기억(2,000건) | — | 136 → 142ms |
| 그 밖의 읽기 | 2~7ms | 3~19ms(KPI 104ms) |

600화 검토함이 남은 이유: 후보·relation·멤버 ~12k 건 읽기(~185ms)와 4.7MB 응답 조립(~150ms). 데이터 양 비용이라 페이지 나누기 없이는 줄지 않는다 → 브리프.

### 5. 회귀 가드

- `tests/test_mongo_list_query_plans.py`(신규, live Mongo 12셀): 저장소 메서드가 실제로 보낸 find 명령을 command listener 로 잡아 explain 한다. 다른 프로젝트 문서를 섞어 둔 상태에서 다음을 본다.
  - 판독 문서 ≤ 반환 문서
  - 판독 키 ≤ 반환+1
  - COLLSCAN 없음
  - 메모리 SORT 없음(멤버 목록만 프로젝트 안 정렬 허용)
  - 반환 수 = 대상 수
- `tests/test_list_round_trips.py`(신규 7셀): in-memory 저장소 호출을 세어 원고 3↔6개, 그룹 2↔5개에서 호출 수가 같은지 본다. 내용 셀도 있다.
  - 원고: 버전 없음, job 없는 버전, 저장 뒤 최종 저장, 최종 저장 뒤 저장
  - 검토함: 승격 후보 제외, 단건=목록 그룹 요약, 한 후보의 충돌 둘이 각자 정본, 다른 프로젝트 정본은 None
- `tests/test_review_inbox_identity_groups.py` +1: 판정 상대가 **검토함에는 보이지만 다른 그룹**이면 그 근거를 싣지 않는다. 한 바퀴 구조에서 roster 검사가 따로 서게 되어 생긴 무셀 축이다.
- 인덱스 고정 셀 갱신: `test_core_sot_mongo_indexes`·`test_analysis_mongo_indexes`·`test_identity_groups_mongo`·`test_gate_findings_mongo`.

### 6. 검토함 페이지 나누기 A (SoT v1.9.9)

- `ReviewInboxService.list_page(limit, after)`: 항목 = 그룹 하나 또는 그룹 없는 후보 하나. 후보 id 순으로 훑어 그룹은 첫 가시 멤버 자리에 둔다. 커서 = 마지막 항목 키(첫 후보 id). 충돌 정본은 페이지 항목 것만 읽는다. in-memory 저장소는 넣은 순서라, 커서 비교와 맞도록 후보를 id 로 정렬한다(Mongo 는 이미 `_id` 순이라 무변).
- `count()` + `GET …/review-inbox/summary`. `/{candidate_id}` 보다 먼저 등록한다("summary" 가 후보 id 로 잡히지 않게).
- 상수 `REVIEW_INBOX_PAGE_DEFAULT=50`·`REVIEW_INBOX_PAGE_MAX=200`(라우터 `Query(ge=1, le=200)`).
- 프런트:
  - `listReviewInbox(projectId, {limit, after})`·`getReviewInboxSummary`
  - 개요는 summary 를 읽는다
  - 검토함에 "N / M개 표시" + "더 보기"를 둔다. 이어 붙일 때 후보 id 로 중복을 거른다
  - 검토 뒤 다시 읽을 때 보이던 항목 수가 한 페이지를 넘으면 그만큼(상한 200) `limit` 으로 받는다
- 가드:
  - `tests/test_review_inbox_pagination.py`(신규 6): 항목 경계, 커서로 끝까지 한 번씩, 무분할 순서 = 이어 붙인 순서, 기본 50·상한 422, 검토 뒤 건너뜀 없음, summary
  - `test_list_round_trips` +1 단언: summary 가 승격 후보 제외
  - vitest +3(마지막 페이지 버튼 없음 · 커서 이어 붙임과 중복 제거 · 펼친 수만큼 재조회), 개요 +1 단언(summary URL)
  - 경로 수 고정값 갱신(`test_application_api` 26→27 · `test_auth_api` project tier 83→84, 전체 114→115)
- 600화(p95/p50): 첫 페이지 50항목(후보 429) 645KB 269/146ms · summary 100/49ms · 단건 217/136ms. 응답은 줄었지만 서버가 여전히 검토함 전체를 읽는다 → B 설계 `docs/plans/review-inbox-storage-paging-design.md`(Draft, 추천 B1 창 스캔).

## Mutation testing

`git status --short` 빈 상태에서 커밋 뒤 변이 → 테스트 → `git checkout` 복원 → 트리 깨끗 확인.

| # | 변이 | 결과 |
|---|---|---|
| 1~8 | 새 인덱스 8개 각각에서 `_id` 꼬리 제거·키 교체 | 8/8 실패(`test_mongo_list_query_plans` 해당 셀) |
| 9 | 원고 payload 가 prefetch 무시 | 실패(원고 목록 왕복) |
| 10 | 장면 payload 가 prefetch 무시 | 실패(장 목록 왕복) |
| 11 | 장 확인을 원고마다 | 실패(원고 목록 왕복) |
| 12 | 가장 오래된 버전을 최신으로 | 실패(내용 셀) |
| 13 | job 을 스냅샷 무관하게 짝지음 | 실패(내용 셀) |
| 14 | Mongo 버전 일괄에서 draft 필터 제거 | 실패(plan) |
| 15 | Mongo job 일괄에서 snapshot 필터 제거 | 실패(plan) |
| 16 | 승격 여부를 후보마다 | 실패(검토함 목록·단건 왕복) |
| 17 | 승격 무시 | 실패(승격 셀) |
| 18 | 멤버를 그룹마다 | 실패(왕복) |
| 19 | 근거가 타입 무시 | 실패(기존 셀) |
| 20 | 근거가 roster 무시 | **처음엔 생존** → 셀 추가 후 실패 |
| 21 | 근거가 오래된 것 선택 | 실패(기존 셀 2) |
| 22 | 단건이 목록 전체를 다시 만듦 | **생존 — 등가 변이**. 목록이 이제 왕복 몇 번으로 끝나 왕복 수가 같다. 남는 차이는 CPU 뿐이라 가드하지 않는다 |
| 23 | Mongo 승격 일괄 id 필터 제거 | **처음엔 생존** → 내용 단언 추가 후 실패 |
| 24 | Mongo 멤버 일괄이 다른 프로젝트까지 | 실패(plan) |
| 25 | 충돌 정본을 항목마다 조회 | 실패(목록 왕복) |
| 26 | 충돌 정본을 엉뚱하게 짝지음 | **처음엔 생존** → 충돌 둘 셀 추가 후 실패 |
| 27 | 다른 프로젝트 정본을 남김 | **처음엔 생존** → 같은 셀에서 실패 |
| 28 | Mongo 정본 일괄이 전부 읽음 | 실패(plan) |
| 29 | 페이지를 후보 단위로(그룹 쪼갬) | 실패(항목 경계 셀) |
| 30 | 커서 `>=`(겹침) | 실패 4 |
| 31 | 커서를 오프셋처럼 | 실패 3 |
| 32 | next_cursor 없음 | 실패 4 |
| 33 | 후보 정렬 없음(in-memory 넣은 순서) | 실패 2 |
| 34 | total 제거 | 실패 25(크래시 — 약한 변이) |
| 35 | 상한 100000 | 실패(422 셀) |
| 36 | 기본 200 | 실패(기본 50 셀) |
| 37 | summary 가 승격 후보까지 셈 | **처음엔 생존** → 승격 셀에 summary 단언 추가 후 실패 |
| 38 | (프런트) 이어 붙일 때 중복 제거 없음 | 실패 |
| 39 | (프런트) 재조회가 첫 페이지만 | 실패 |
| 40 | (프런트) 이어 붙이지 않고 교체 | 실패 2 |
| 41 | (프런트) 더 보기 항상 표시 | 실패 2 |
| 42 | (프런트) 개요가 summary 대신 목록 경로 | 실패(첫 변이는 등가로 잘못 만들어 재작성) |

## Issues found

- 3화 분석이 외부 공급자 `fallback chain exceeded the total time budget` 로 실패했다(코드 아님). 30화가 끝난 뒤 3화만 다시 넣는다.
- 전수 중에 브리프를 추가해서 문서 개수 가드 1건이 빨갰다(3265 passed / 1 failed). 개수를 맞춘 뒤 가드 단독 통과. 기준선은 문서 정리 뒤 재측정한 값을 쓴다.
- 운영 DB 의 `drafts` 에는 `uniq_draft_position`·`uniq_scene_position` 이 없다. 둘 다 OU·장면 migration 이 거는 인덱스라 의도일 수 있다. 확인만 하고 손대지 않았다.
- 미처리 같은 패턴(30초 스윕):
  - `auth/users_mongo.py:142` 탈퇴 대기 사용자 조회의 `_id` 정렬 — 워커 경로, 사용자 수 규모라 보류.
  - `identity_groups_mongo.py` relation 목록은 프로젝트 안 메모리 SORT — 프로젝트 단위라 보류.

## Next steps

- B 착수 시점(트리거: 실프로젝트 검토함 1,000건 또는 목록 p95 200ms 초과) · `total_entries` 처리안(설계 문서 계약 영향 ①~③).
- 작품 기억 목록도 같은 페이지 규칙을 따를지(2,000건 1.2MB·p95 ~140ms).
- 운영 스택 재빌드는 30화 실행이 끝난 뒤(새 인덱스는 기동 시 생성).
- v1.9.7 30화 결과 정리 + 3화 재투입.
