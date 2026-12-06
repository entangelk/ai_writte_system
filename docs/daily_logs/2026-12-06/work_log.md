# 2026-12-06 작업 로그

## Goals

- v1.9.7(정체성 판정 v3)로 실연재 웹소설 코퍼스 1~30화를 다시 돌린다(오너: *"v1.9.7로 30화 다시 돌려줘"*).
- 외부 AI 호출을 뺀 내부 API 속도를 자료가 많아졌을 때 기준에 맞춘다 — DB 인덱스·조회 방식(오너: *"외부 API가 느린건 감안하고 그 속도를 제외한 속도들… DB 인덱싱이라던지 캐싱전략 같은거. 자료들이 많아지면 그 속도"*).

## User Decisions and Rationale

- **속도 목표**: API 속도에 국제표준 수치는 없다. 오너가 말한 "500ns"는 HTTP 왕복 하나도 들어가지 않는 값이라 500ms 로 이해했다. 목표를 업계 관행인 **외부 AI 호출 제외 읽기 p95 200ms·쓰기 p95 500ms** 로 잡고 보고했다. 오너 이의 없음.
- **캐시는 넣지 않았다.** 느린 원인이 DB 왕복 횟수(N+1)와 인덱스였다. 캐시는 무효화 규칙이 새 계약이 되므로, 원인을 없애는 쪽을 먼저 했다.
- **검토함 페이지 나누기 — A 채택, B는 설계만**(오너: *"A로 가고, 흠... B도 금방 차지 않을까? 작업은 A만 B는 설계부터 해보자구"*). B가 금방 찰지에 대한 답: 검토함은 화당 ~7건 늘어 미검토 시 ~140화에 1,000건(B 트리거)이다. 오래 연재하는 작품에서는 실제로 닥친다 → 설계 문서를 지금 써 둔다.
- **검토함 페이지 나누기는 오너 결정으로 올렸다**(오너: *"페이지 나누기 브리프 써줘"*). 응답 계약과 화면이 바뀌기 때문이다. 브리프: `docs/plans/review-inbox-pagination-decisions.md`(Proposed, 추천 A).
- **B1(창 스캔) 착수**(오너: *"그래 B1으로 가봐."*). 설계 문서의 추천안이다.
- **`total_entries` 는 ① 제거로 정했다**(설계 문서 계약 영향 ①~③ 중 추천안). 오너가 B1 을 고르며 추천 묶음을 받았고, ②(첫 페이지만 계산)는 첫 페이지를 다시 O(N) 으로 만들고 ③은 B1 을 하는 이유를 없앤다. 화면은 "N / M개 표시" 대신 "N항목 표시"를 쓴다. 전체 개수는 개요의 summary 가 이미 준다.
- **인덱스는 설계보다 하나 줄었다.** 설계는 멤버·relation 역조회 인덱스를 적었고 구현 중 4개(멤버 후보·그룹, relation left·right)를 걸었다. 실측해 보니 unique 인덱스가 `candidate_type` 값마다 건너뛰며(seek) 그룹 → 멤버·왼쪽 끝 조회를 이미 받았다(3종 혼합 3,000건: 반환 120 / 키 129, 반환 20 / 키 27). 쓰기 비용만 늘리는 둘은 빼고, 후보 → 멤버·오른쪽 끝 → relation 두 개만 남겼다. 검토 큐에는 후보 → 열린 충돌 인덱스 하나를 더했다.
- **같은 이름의 인물 관찰은 같은 사람으로 묶는다. 동명이인은 별도 태그로 구분한다**(오너: *"같은 이름이면 같은 사람으로 묶자, 다만 동명 이인은 구분해서 넣을 수 있는 별도의 태깅도 하나 있어야겠지"*). §8 의 남은 contradicted 1개(원고 안 설정 충돌)를 보고 정했다. 태그를 누가·어디에 붙이는지는 결정 브리프로 올린다.
- **동명이인 브리프는 추천대로 정했다: D1 A · D2 C(C1 먼저) · D3 A**(오너: *"추천대로 가자"*). 이렇게 된다.
  - 같은 이름 키를 가진 인물 관찰은 판정 없이 묶는다(`source="same_name"`).
  - 태그는 `homonym_tag` 선택 필드로 둔다. 작가가 검토함에서 붙인다.
  - 추출기가 태그 중에서 고르는 C2 는 C1 을 써 본 뒤에 연다.

  이유는 브리프와 같다. 잃는 설정 충돌 신호는 정본 대조가 이미 띄운다. 로컬 1인 단계라 등록부(D3-B)는 크다. 브리프: `docs/plans/character-same-name-homonym-decisions.md`.
- **줄거리 표현도 이력에서 지운다**(오너: *"이력에서도 지워줘, 그리고 운영 스택 재빌드해줘"*). 작업 로그(2026-12-05 · 12-06)에 주인공 정체를 적은 표현이 세 곳 있었다. 이름은 아니지만 작품을 알아볼 수 있다. 처리 순서:
  1. 현재 트리를 먼저 일반화했다.
  2. push 전 43커밋을 `git filter-repo --refs origin/main..main --replace-text` 로 다시 썼다.
  3. reflog 를 만료하고 `gc --prune=now` 를 돌렸다.

  다시 쓰기 전후 트리는 같다(diff 0). 모든 ref 에서 해당 표현은 0건이다. 이 로그와 HANDOFF 의 해시는 다시 쓴 뒤 값이다. 운영 스택은 `aaf73e50` 로 재빌드했다. 새 경로가 401(없는 경로 404)로 답하는 것을 확인했다.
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

### 7. 검토함 창 스캔 B1 (SoT v1.9.10)

- `ReviewInboxService.list_page` 를 창 스캔으로 바꿨다. 커서 뒤 needs_review 후보를 `_id` 순으로 `max(limit×2, 8)` 개씩 읽고(모자라면 두 배씩), 그 후보가 속한 그룹과 그 그룹 roster 멤버가 속한 그룹까지만 계산한다(`_InboxGraph`, 요청 안에서만 쓰는 작업 메모 — 요청 사이 캐시가 아니다).
- 배정 규칙은 v1.9.9 그대로다. non-closed 그룹을 (created_at, group_id) 순으로 보고, 가시 roster 가 2 이상인 첫 그룹에 배정한다. 항목 키는 그 그룹에 배정된 멤버의 최소 id 다. 키가 자기 id 가 아니면 이미 낸 항목이라 건너뛴다. 두 단계 적재가 필요한 이유: 멤버가 더 오래된 다른 그룹에 배정되면 키가 뒤로 밀린다.
- 근거 요약은 페이지에 든 그룹만 계산한다. roster 의 조상 사슬(`supersedes_candidate_id`)을 깊이만큼 일괄로 읽고, relation 은 그 id 들에 닿는 것만 읽는다(`$or` left·right).
- `get_item` 도 같은 그래프로 그 후보와 그 그룹만 읽는다. `count()` 는 needs_review id 만(인덱스 covered) 읽고 승격 id 를 뺀다.
- v1.9.9 전체 계산은 `_list_page_full` 로 남겨 `list_items` 와 대조 테스트의 정답으로 쓴다.
- 새 저장소 메서드:
  - 분석: `list_needs_review_after` · `list_needs_review_candidate_ids` · `list_candidates_by_ids`
  - 정체성: `list_members_for_candidates` · `list_members_for_groups` · `list_groups_by_ids` · `list_relations_touching`
  - 검토 큐: `list_open_for_candidates`
- 새 인덱스 3개: `candidate_identity_group_members_by_candidate` · `candidate_identity_relations_by_right` · `review_queue_by_project_candidate_status`.
- 계약: 목록 응답에서 `total_entries` 를 뺐다. 화면은 "N항목 표시".
- 가드:
  - `tests/test_review_inbox_window_scan.py`(신규): 무작위 고정 시드 30개(Mongo 4개)로 겹치는 그룹·닫힌 그룹·created_at 동률·거절·대체·승격·이름 교정 사슬·조상 id relation 을 만든다. limit 1·2·3·7·50 으로 끝까지 넘기며 매 페이지를 v1.9.9 결과와 비교한다. 임의 커서(사라진 후보 id·`""`·`"~"`)도, 단건·개수도 비교한다. 시드가 어려운 경우를 실제로 만드는지 셌다(30 시드: 여러 그룹 소속 56 · 키가 밀린 그룹 15 · 조상 relation 이 근거인 후보 12).
  - `test_list_round_trips`: 1항목 페이지의 왕복이 그룹 6개와 30개에서 같다(창이 커지면 실패). 목록·단건이 프로젝트 전체 읽기 메서드를 부르지 않는다(v1.9.9 로 되돌리면 실패 — 왕복 "수"만으로는 못 잡는다). 테스트 시계는 분 단위 전진으로 바꿨다(종전 시계는 6칸 뒤 분 값이 60을 넘었다).
  - `test_mongo_list_query_plans` +5 셀: 프로젝트 문서 3건 중 일부만 물어, 인덱스가 없으면 같은 프로젝트의 나머지 키까지 읽어 실패하게 했다.
  - 인덱스 고정값 갱신(`test_identity_groups_mongo`).
  - `total_entries` 단언 제거, 응답에 없음을 단언.
- 600화(호스트 uvicorn, 20회, p95/p50):

| 경로 | v1.9.9 A | v1.9.10 B1 |
|---|---|---|
| 첫 페이지(50항목, 후보 429) | 269 / 146ms | **96 / 61ms** |
| 중간 페이지 | — | 81 / 71ms |
| 마지막 페이지 | — | 34 / 32ms |
| `limit=200` | — | 235 / 196ms(2.6MB — 전송량이 지배) |
| summary | 100 / 49ms | **16 / 13ms** |
| 단건 | 217 / 136ms | **15 / 14ms** |

  첫 페이지가 무거운 것은 복제본의 큰 그룹(멤버 46, 그룹 27개) 때문이다. 설계 문서의 "큰 그룹" 위험이 실측에서는 96ms 로 목표 안이다. `limit=200` 은 상한 요청이라 응답 크기가 지배한다(목표 밖이지만 화면이 펼친 수만큼만 보낸다).

### 8. 코퍼스 재실행 — v1.9.7 1~30화 + 3화 재투입

- 깨끗한 HEAD(`9cb09bea`)로 재빌드해 새 프로젝트에 1~30화를 넣었다. 3화만 외부 공급자 시간 예산 초과로 실패해, 30화 뒤 같은 프로젝트에 다시 넣어 성공했다. 그래서 3화는 30화 **뒤에** 분석됐다(회차 순서가 어긋난 1건).
- 지표는 저장소 밖 스크립트로 운영 DB 에서 셌다. v1.9.6 프로젝트에 돌려 2026-12-05 §9 표와 같은 값이 나오는 것을 먼저 확인했다.

| 항목 | v1.9.6 | v1.9.7 |
|---|---|---|
| 화당 평균(2화~) | 10.1분 | 10.6분 |
| run 당 판정 행 최대 · 상한 20 도달 | 17 · 0/30 | 14 · 0/30 |
| 검토함 20화 / 30화(3화 재투입 뒤) | 140 / 205 | 143 / 218(221) |
| 인물 판정 same / different / uncertain | 102 / 11 / 6 | 107 / **3 / 1** |
| 인물 그룹 contradicted | 2 | **1** |
| 사건 판정 different / same | 54 / 9 | 64 / 7 |
| 떡밥 후보 · 답 · 회수 연결 | 17 · 4 · 3 | 24 · 7 · **7** |
| 이름 갈래 | `주인공` 1(후보 9) | `주인공` 1(후보 7) |

- **판정 v3 효과**: 인물 different 11→3, uncertain 6→1. v1.9.6 의 "같은 사람의 다른 특성이라 다르다" 오독은 사라졌다.
- **남은 contradicted 1개는 오독이 아니라 원고 관찰끼리의 설정 충돌**이다. 주인공 그룹(멤버 52)에서 1화 관찰과 뒤 회차 관찰이 주인공의 정체를 서로 다르게 적는다(작품을 알아볼 수 있어 내용은 적지 않는다). 판정기는 둘이 동시에 성립하지 않는다며 different 3쌍을 냈다(모두 1화 관찰이 한쪽 끝). 오너 결정(위): 같은 이름이면 같은 사람.
- 회수 연결은 답 7개 전부에 붙었다(v1.9.6 은 답 4 중 3).

### 9. 같은 이름 = 같은 인물 · 동명이인 태그 C1 (SoT v1.9.11)

오너가 브리프를 추천대로 정했다(위 결정). 구현:

- **이름 키 한 곳** — `memory/scope.character_key`: 정규화 이름 + (`#` + 정규화 태그). 판정 shortlist 와 `derive_scope` 가 쓴다. 태그 없는 키는 종전과 같다.
- **인물은 판정 없이 묶는다** — `identity_judging._link_same_name`. AI 호출·run 예산·모순 표시가 없다. relation 은 `source="same_name"`, 그룹마다 하나다. 옛 different 가 있어도 묶는다. 판정 규칙은 사건·떡밥에만 남는다.
- **`homonym_tag`** — 인물 관찰의 선택 필드. 추출기가 내면 버린다(D2: 작가만 만든다).
- **`POST …/candidates/{cid}/homonym-tag`** — 이름 교정과 같은 모양의 검토 대기 새 버전을 만든다. 그 뒤 이름 키로 다시 묶고, 옛 그룹 revision 을 올린다. 게이트웨이가 없어도 된다(그룹 검토 서비스가 judge 없는 판정 서비스를 직접 쓴다). `correct_pending_name` 과 몸통이 같아 `_mint_pending_successor` 로 뽑았다.
- **화면** — 검토함 인물 후보마다 "동명이인 태그" 버튼·입력. 라벨 3곳(검토함·작업 공간 패널·작품 기억)에 "동명이인 태그".
- **테스트 이관** — 판정 의미(재사용·예산·대표·모순·병합·감사 행)를 잠그던 셀들은 인물 후보를 도구로 썼다. 같은 텍스트끼리 고르는 테스트용 retriever(`_SameTextRetriever`)를 붙인 사건 후보로 옮겼다. 단언은 그대로다. 인물 셀은 새 규칙을 잠그는 셀로 바꿨다(`SameNameCharacterTest` 5 · runner 2).
- **신규 셀**: `test_homonym_tag.py` 6(요청 경로) · 스키마 2 · 추출기 1 · 이름 키 1 · vitest 1. 계약 가드 두 곳을 올렸다(분석 오류 선언 27→28, project tier 84→85 / 전체 116).
- **활동 로그 범위 32→33**: `candidate_homonym_tagged` 를 기록 대상에 넣었다. 범위 확대는 오너 결정 축이다(`test_activity_actions`). 같은 모양의 그룹 이름 교정(v1.8.78)이 기록되는 선례를 따랐다. 오너에게 보고한다.
- **기준선**: backend 3300 passed / 1 skipped / 5229 subtests · vitest 560. 첫 전수는 활동 카탈로그 가드 2건이 빨갰다(범위 수·UI 라벨). 고친 뒤 다시 돌린 값이다.
- `frontend/src/api/schema.d.ts` 재생성에 v1.9.9 의 `GET …/review-inbox/summary` 가 함께 들어갔다. 그 슬라이스가 재생성을 빠뜨렸었다.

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
| 43 | B1: 그룹 순서를 created_at 없이 group_id 로 | 실패(대조) |
| 44 | B1: 가시 멤버 1인 그룹도 그룹 | 실패 |
| 45 | B1: 항목 키 = roster 최소(배정 무시) | 실패(대조) |
| 46 | B1: 둘째 단계 적재 생략 | 실패 |
| 47 | B1: 그룹 멤버마다 항목 | 실패 |
| 48 | B1: batch 한 번만 | 실패(대조) |
| 49 | B1: 하나 더 찾기(limit+1) 없음 | 실패 4 |
| 50 | B1: 조상 사슬 안 따라감 | 실패(대조) |
| 51 | B1: relation 오른쪽 끝 roster 검사 생략 | 실패 |
| 52 | B1: 승격 후보 가시 | 실패 |
| 53 | B1: 상태 무시(거절·대체도 가시) | 실패 4 |
| 54 | B1: 닫힌 그룹 살아 있음 | 실패 |
| 55 | B1: count 가 승격 후보까지 셈 | 실패 3 |
| 56 | B1: 단건이 resolve 생략 | 실패 2 |
| 57 | Mongo: 커서 `$gte` | 실패 81(Mongo 대조) |
| 58 | Mongo: relation `$or` 오른쪽 갈래 삭제 | 실패(계획 셀) |
| 59 | 인덱스 members_by_candidate 삭제 | 실패 2(계획·고정값) |
| 60 | 인덱스 relations_by_right 삭제 | 실패 2(계획·고정값) |
| 61 | 인덱스 review_queue 후보 축 삭제 | 실패(계획 셀) |
| 62 | 인덱스 members_by_group 삭제 | **고정값만 실패** → 실측으로 unique 가 받는 것을 확인하고 인덱스를 뺐다(left 도 같음) |
| 63 | 인물을 판정 경로로 되돌림 | 실패 7(서비스·runner) |
| 64 | 이름 키에서 태그 제외 | 실패 5(키·묶기·요청) |
| 65 | 추출기가 태그를 버리지 않음 | 실패(추출기 셀) |
| 66 | 태그 뒤 다시 묶지 않음 | 실패 3 |
| 67 | 옛 그룹 revision 안 올림 | 실패 2(낡은 승인 409·revision) |
| 68 | 옛 different 를 존중해 묶지 않음 | **첫 회 생존** — 셋째 후보가 다리를 놓아 셀이 공허했다. 둘로 줄여 재실행 → 실패 |
| 69 | 같은 그룹 건너뛰기 제거(relation n²) | 실패(relation 수) |
| 70 | 빈 태그가 태그를 지우지 않음 | 실패(지우기 셀) |
| 71 | replay 에도 활동 행 | 실패(replay 셀) |
| 72 | 바뀌는 것 없어도 수용 | 실패 2 |
| 73 | 인물 외 타입 거절 분기 제거 | **생존** — 스키마가 같은 400 을 이미 낸다. 중복 분기를 지웠다 |
| 74 | 화면이 태그를 다듬지 않고 보냄 | 실패(vitest) |

## Issues found

- 3화 분석이 외부 공급자 `fallback chain exceeded the total time budget` 로 실패했다(코드 아님). 30화가 끝난 뒤 3화만 다시 넣는다.
- 전수 중에 브리프를 추가해서 문서 개수 가드 1건이 빨갰다(3265 passed / 1 failed). 개수를 맞춘 뒤 가드 단독 통과. 기준선은 문서 정리 뒤 재측정한 값을 쓴다.
- 운영 DB 의 `drafts` 에는 `uniq_draft_position`·`uniq_scene_position` 이 없다. 둘 다 OU·장면 migration 이 거는 인덱스라 의도일 수 있다. 확인만 하고 손대지 않았다.
- 미처리 같은 패턴(30초 스윕):
  - `auth/users_mongo.py:142` 탈퇴 대기 사용자 조회의 `_id` 정렬 — 워커 경로, 사용자 수 규모라 보류.
  - `identity_groups_mongo.py` relation 목록은 프로젝트 안 메모리 SORT — 프로젝트 단위라 보류.

## Next steps

- B1 뒤에도 남는 것: 큰 그룹(가시 멤버 수십)이 든 페이지는 그 그룹을 페이지마다 다시 읽는다. 실측 96ms 라 손대지 않았다. 문제가 되면 설계 문서의 roster 캐시.
- 작품 기억 목록도 같은 페이지 규칙을 따를지(2,000건 1.2MB·p95 ~140ms).
- 운영 스택 재빌드는 30화 실행이 끝난 뒤(새 인덱스는 기동 시 생성).
- 동명이인 C2(추출기가 정의된 태그 중에서 고르기) — C1 을 써 보고 손이 많이 가면 연다. 그때 `known_names` 가 `이름 [태그]` 를 싣는다.
- 같은 이름 묶기 뒤 코퍼스 재실행으로 화당 시간·인물 그룹 수를 확인할지(인물 판정 호출 0 이 된다).
