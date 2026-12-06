# 검토함 저장소 단위 페이지(B) — 설계

**상태**: Implemented — B1(SoT v1.9.10, 오너 2026-12-06: *"그래 B1으로 가봐."*). `total_entries` 는 ① 제거. 구현 기록과 실측은 [작업 로그](../daily_logs/2026-12-06/work_log.md) §7.
**선행**: [`review-inbox-pagination-decisions.md`](review-inbox-pagination-decisions.md) A(v1.9.9, 항목 단위 응답 페이지 + 개수 API).
**정본 SoT**: `docs/system-contract-sot.md` v1.9.9. 이 설계는 계약을 바꾸지 않는 것을 목표로 한다. 바뀌는 곳은 아래 "계약 영향"에 따로 적는다.

## 왜 필요한가 — "B도 금방 차지 않을까?"

A는 응답을 자르지만 서버는 여전히 검토함 전체를 읽는다. 그래서 응답 시간은 프로젝트 크기에 비례한다.

| 600화 복제본(후보 4,100) | p50 | p95 | 응답 |
|---|---|---|---|
| v1.9.8 전체 목록 | 280ms | 355ms | 4.7MB |
| v1.9.9(A) 첫 페이지 50항목 | 146ms | 269ms | 645KB |
| v1.9.9 개수 API | 49ms | 100ms | 87B |

트리거는 "실프로젝트 검토함 1,000건 또는 목록 p95 200ms 초과"다. 실연재 코퍼스에서 검토함은 화당 ~7건 늘었다(30화 205건). 작가가 검토하지 않으면 **~140화에 1,000건**이다. 연재 웹소설은 흔히 200화를 넘으므로, 오래 쓰는 작품에서는 실제로 닥칠 조건이다.

## 지금 서버가 전부 읽는 이유

A의 `ReviewInboxService.list_page` 는 페이지를 자르기 전에 다음을 모두 해야 한다.

1. **검토함 population**: needs_review 후보 전부를 읽고, 그중 승격된 것을 뺀다.
2. **그룹 roster**: 그룹 = non-closed 그룹의 멤버 중 *검토함에 보이는* 후보. 가시 멤버가 2 미만이면 그룹이 아니다. 그래서 멤버 전부와 후보 가시성이 필요하다.
3. **항목 순서**: 후보 id 순으로 훑어 그룹은 첫 가시 멤버 자리에 놓는다. 어떤 후보가 "그룹의 첫 멤버"인지는 그 그룹의 가시 멤버를 다 알아야 정해진다.
4. **근거 요약**: 그룹 roster 안의 최신 SAME relation. relation 은 이름 교정 전의 조상 후보 id(`supersedes_candidate_id` 사슬)로 기록됐을 수 있다.
5. **total_entries**: 전체 항목 수.

## 설계 후보

### B1. 질의 시점 창 스캔(추천)

새 저장 경로 없이, 커서 뒤 후보를 `_id` 순으로 **조금씩** 읽으며 항목을 만든다.

```
cursor 뒤 needs_review 후보를 _id 순으로 batch(= limit × 2) 만큼 읽는다
  └ 이 batch 의 승격 여부를 한 번에(list_promoted_candidate_ids)
  └ 이 batch 후보의 멤버 행을 candidate_id 로 한 번에 → 관련 그룹 id
  └ 그 그룹들의 non-closed 여부, 멤버 전부, 그 멤버 후보들의 가시성을 한 번에
       → 그룹마다 가시 roster, 그리고 roster 의 최소 id(= 항목 키)
  후보마다:
    그룹 없음(또는 가시 roster < 2) → 항목 키 = 자기 id
    그룹 있음 → 항목 키 = roster 최소 id
       키 < 자기 id 이면 이미 앞에서 낸 항목 → 건너뜀
       키 ≤ cursor 이면 앞 페이지 항목 → 건너뜀
  항목이 limit 개 모일 때까지 batch 를 더 읽는다
페이지에 든 그룹들의 근거 요약만:
  roster 와 그 조상 id 로 relation 을 left·right 각각 $in 조회
```

비용은 O(페이지 + 페이지에 든 그룹 크기)다. 프로젝트 크기와 무관하다.

필요한 것:

| 항목 | 내용 |
|---|---|
| 인덱스 | `candidate_identity_group_members {project_id, candidate_id, candidate_type}` — 후보 → 그룹 역조회(지금 unique 는 group_id 가 candidate_id 앞). `candidate_identity_relations {project_id, right_candidate_id, candidate_type}` — right 쪽 $in(지금 unique 는 left 선두). 구현에서 `review_queue {project_id, candidate_id, status}`(페이지 후보의 열린 충돌)를 더했다. 그룹 → 멤버·left 쪽은 unique 가 `candidate_type` 값마다 건너뛰며 받아 따로 걸지 않았다(실측) |
| 저장소 메서드 | `list_needs_review_after(project_id, after, limit)` · `list_members_for_candidates(project_id, ids)` · `list_members_for_groups(project_id, group_ids)` · `get_candidates(project_id, ids)`(가시성·조상 사슬) · `list_relations_touching(project_id, ids)` |
| 조상 사슬 | 페이지 roster 후보들의 `supersedes_candidate_id` 를 따라 일괄 조회(깊이만큼 왕복, 보통 0~1) |

### B2. 읽기 모델(검토함 항목 컬렉션)

`review_inbox_entries {project_id, entry_key, kind, group_id, member_ids, rationale_summary, …}` 를 쓰기 때마다 갱신하고, 목록은 이 컬렉션을 `entry_key` 커서로 읽는다.

- 장점: 읽기는 가장 싸다(페이지 = 한 질의). total_entries 도 count 하나다.
- 단점: 항목을 바꾸는 쓰기 경로가 많다 — 후보 기록, 상태 전이(승인·거절·편집·이름 교정), 승격, 그룹 멤버 추가·병합·상태 변경, relation 기록. 하나라도 빠지면 검토함이 조용히 틀린다. 지금 정본(후보·멤버·relation)에서 매번 계산하는 구조와 두 번째 진실이 생긴다.

### 비교

| 선택지 | 설명 | 장점 | 단점 |
|---|---|---|---|
| **B1. 창 스캔 (추천)** | 커서 뒤 후보를 조금씩 읽고 관련 그룹만 계산 | 새 쓰기 경로 0. 정본에서 매번 계산하는 지금 구조를 유지한다. A 구현을 정답(oracle)으로 두고 대조 테스트할 수 있다 | 그룹이 큰 경우(가시 멤버 수십) 페이지마다 그 그룹을 다시 읽는다. total_entries 를 싸게 못 낸다(아래) |
| B2. 읽기 모델 | 항목 컬렉션을 쓰기 때마다 갱신 | 읽기 최저. 정확한 total | 갱신 누락이 조용한 오답이 된다. 쓰기 경로 9곳 이상에 손이 간다. 재구축 도구도 필요하다 |
| B3. A 유지 + 캐시 | A의 계산 결과를 프로젝트 단위로 캐시하고 쓰기 때 무효화 | 코드 작다 | 무효화 지점이 B2와 같다. 첫 요청은 여전히 O(N) |

**추천 B1.** 로컬 1인 프로젝트 단계에서 "조용히 틀리는 검토함"이 "느린 검토함"보다 나쁘다. B1은 틀릴 자리를 새로 만들지 않는다. 측정 뒤에도 부족하면 B2를 그때 본다.

## 계약 영향(B1)

| 필드 | A(v1.9.9) | B1 | 처리안 |
|---|---|---|---|
| `items`·`next_cursor` 순서·키 | 첫 등장·첫 후보 id | 같다 | 무변 — 대조 테스트로 잠근다 |
| `total_entries` | 정확 | 싸게 못 낸다(전체 그룹 계산 필요) | **① 제거로 결정**(B1 착수와 함께). 화면은 "N항목 표시" |
| 개수 API `candidate_count` | needs_review 전부 읽어 승격 제외 | needs_review **id 만**(인덱스 covered, 본문 판독 0) + 그 id 의 승격 여부 `$in` 한 번 | 응답 무변. 집계(`$lookup`)안보다 단순해 이쪽으로 했다. 600화 p95 100→16ms |

## 검증 계획

- **대조 테스트(over-strict 축)**: 무작위 고정 시드로 후보·그룹·relation·승격·이름 교정 사슬을 만든다. 그 위에서 A(`list_page`, 전체 계산)와 B1을 모든 limit(1, 2, 3, 7, 50)으로 끝까지 넘긴다. 두 결과(항목 순서·roster·근거 요약·커서)가 같아야 한다. A 구현은 테스트 oracle 로 남긴다.
- **왕복 수(under-strict 축)**: `test_list_round_trips.py` 방식으로 후보 수를 늘려도 한 페이지의 저장소 호출 수가 같은지 본다. 그룹 크기에만 비례해야 한다.
- **실행 계획**: `test_mongo_list_query_plans.py` 에 새 인덱스 셀을 더한다(판독 ≤ 반환, SORT·COLLSCAN 없음).
- **규모 측정**: v1.9.8 하니스(600화 복제본)로 첫 페이지·중간 페이지·마지막 페이지 p95. 목표 200ms.

## 위험

- **큰 그룹**: 가시 멤버 수십인 그룹(주인공)이 있으면 그 그룹이 든 페이지마다 멤버 전부와 relation 을 읽는다. 측정에서 문제면 그룹 roster 만 따로 캐시한다(무효화: 멤버·상태 변경).
- **창이 비는 경우**: 커서 뒤 후보가 대부분 이미 낸 그룹의 비-첫 멤버면 batch 를 여러 번 읽는다. batch 를 키워 가는 방식(×2)으로 상한을 둔다.
- **조상 사슬 깊이**: 이름 교정을 여러 번 하면 깊어진다. 지금 A도 같은 비용이다.

## 이번에 정하지 않는 것

- ~~B 착수 시점~~ — 오너 지시로 B1 착수(2026-12-06).
- ~~`total_entries` 처리안~~ — ① 제거.
- 작품 기억 목록 페이지(별도 결정, 브리프 A 후속 고려).
- B2 읽기 모델.
