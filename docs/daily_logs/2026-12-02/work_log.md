# 2026-12-02 Work Log

## Goals
- 배포에서 "글쓰기 생성이 진행이 안 된 것 같다"는 오너 보고의 원인을 읽기 전용으로 확인한다.
- 오너 결정에 따라: ① 장면에 (다시) 들어왔을 때 생성 중인지 확인할 수 있게 한다 ② 백그라운드 "다음 장면 시작" 생성이 끝나면 다음 장면을 **초안 상태로 자동 생성**한다 ③ 다음 장면이 이미 있으면 이전 장면에서 다음 장면을 만들지 못하게 화면·서버 양쪽에서 막는다.

## Completed work

### 1. 배포 진단(읽기 전용)
- 배포 서버(역할 별칭: 배포 호스트)에서 컨테이너 상태·생성 워커/앱/게이트웨이 로그·`writing_generation_jobs`·`writing_drafts_scratch`를 조회만 했다.
- 결과: 마지막 생성 job 은 `continue_scene`·`intent=start_next_unit`·`output_length=long` 이었고 09:42:56 KST 에 워커가 받아 09:48:35 KST 에 `succeeded` 로 끝났다(약 5분 40초, 실패·재시도 없음). 결과는 scratch 에 정상 저장, 같은 시간대 에러 로그 없음.
- 원인: 에러가 아니다. 진행 표시(`useGenerationJobs`)가 **생성 버튼을 누른 세션의 메모리에만** 있어서, 생성 중에 다른 화면에 갔다가 클릭으로 들어오면 진행 표시도 결과도 없었다. 새로고침 시 scratch 패드가 끝난 결과를 다시 보여 준 것이 오너가 본 "새로고침하니 뜬다"다.
- 같은 조사에서 다음 장면 흐름도 대조: 2026-08-28 D6=A 와 2026-10-05(SoT v1.8.79) 결정은 "결과의 버튼으로 다음 장면을 연다"였고 **자동 생성은 결정된 적이 없다**(10-05 로그가 "생성 즉시 자동 저장/유료 accept 재도입은 결정하지 않았다"고 명시).

### 2. 백엔드 — 장면 초안 저장소(`scene_drafts`)
- `core_sot/models.py`: `SceneDraft(project_id, draft_id, body, source_request_id, created_at)` — version 이 아닌 서버 보관 AI 초안.
- `core_sot/repository.py`·`service.py`(in-memory)·`mongo_repository.py`: `get_scene_draft`·`find_scene_draft_by_request`·`put_scene_draft`·`record_next_scene_draft`(Scene 삽입 + 뒤따르는 보관 Scene 밀기 + 초안을 한 트랜잭션, 단일 writer 폴백은 before-image 복원 — `record_start_next_unit` 선례). Mongo 인덱스 `uniq_scene_draft`·`uniq_scene_draft_request`. project/draft purge(Chapter cascade 는 draft purge 경유)에 포함.
- `CoreSotService.has_next_scene` — 같은 장에서 현재 Scene 뒤의 **활성** Scene 존재. `open_next_scene_draft` — 정책 검사 뒤 현재 Scene 바로 뒤에 Scene 을 열고 초안 저장. 같은 `request_id` 재실행은 기존 Scene 재사용 + 초안 본문 갱신(재차지 멱등). `get_scene_draft` — version 이 있으면 `None`(정본 우선).
- 효과: 자동으로 열린 장면의 생성문이 새로고침·다른 기기에서도 남고, 정본(version)은 사람이 저장할 때만 생긴다.

### 3. 백엔드 — 생성 job·HTTP
- `writing/generation_job.py`: job 에 `next_scene_draft_id`, `list_active_for_draft`, `mark_succeeded(next_scene_draft_id=)`. Mongo 매핑 동반.
- `writing/generation_worker.py`: 성공한 `start_next_unit` job 이 `_open_next_scene` 으로 Scene 을 연다. `NextSceneExists`(생성 중에 다음 장면이 생김)·기타 실패는 job 을 실패시키지 않는다(생성·과금은 이미 성공, 결과는 scratch, 수동 버튼이 대체 경로). `main.build_async_generation_collaborators` 가 `core_sot` 를 넘긴다.
- `routers/writing.py`: generate `start_next_unit`(+`current_position`)은 유료 호출 전 `has_next_scene` → **409 `next scene already exists`**(없는 원고 404, 계층 무결성 503). `GET …/writing/draft-state?draft_id=` → `{draft_id, active_jobs, next_scene_exists}`. job payload 에 `next_scene_draft_id`.
- `routers/notes.py`·`api/models.py`: `GET …/drafts/{did}/scene-draft` → `{draft_id, body, created_at}`(초안 없음/저장본 있음 = `body=null`).
- operation: 프로젝트 tier 79→**81**, 전체 110→**112**.

### 4. 프론트엔드
- `useGenerationJobs.ts`: 장면 진입 시 `getWritingDraftState` 로 대기·실행 중 job 을 되찾아 track(폴링이 끝까지 따라감), `nextSceneExists` 노출, 자동으로 장면을 연 job 이 끝나면 `true` 로.
- `DraftEditor.tsx`: version 이 없고 이동 seed 도 없는 장면은 `getSceneDraft` 로 서버 초안을 미저장 본문으로 열고 "AI가 만든 다음 장면 초안입니다…" 안내. job 이 `next_scene_draft_id` 로 끝나면 "다음 장면을 초안 상태로 만들었습니다 · 다음 장면 열기" 링크(이탈 가드 존중). 다음 장면이 있으면 `onCreateNextScene` 을 넘기지 않아 결과·복구 패드의 "이 내용으로 다음 장면 만들기" 버튼이 사라진다.
- `WritingPanel.tsx`: `nextSceneExists` 면 "같은 장의 다음 장면 시작" 라디오와 제목/목표 입력을 숨기고, 숨은 선택이 요청에 실려 나가지 않게 실제 전송 intent 를 `append_current` 로 계산한다. 비동기 다음 장면 생성 시작 안내 문구를 "완료되면 다음 장면이 초안 상태로 만들어집니다"로.
- `client.ts`·`schema.d.ts`(gen:api): `getWritingDraftState`·`getSceneDraft`·`SceneDraft`·`WritingDraftState`.

## Files changed
- 백엔드: `core_sot/{models,repository,service,mongo_repository}.py`, `writing/{generation_job,generation_job_mongo,generation_worker,http_models}.py`, `routers/{writing,notes,admin}.py`(admin 은 컬렉션 수 주석), `api/models.py`, `main.py`
- 프론트: `api/client.ts`, `api/schema.d.ts`, `writing/useGenerationJobs.ts`, `writing/WritingPanel.tsx`, `drafts/DraftEditor.tsx`
- 테스트: `tests/test_scene_drafts.py`(신설 12), `test_core_sot_mongo.py`(+1 패리티), `test_core_sot_mongo_indexes.py`, `test_writing_generation_worker.py`(+4), `test_writing.py`(+9, 봉투 키 갱신), `test_writing_scratch.py`(실제 장면으로 정정), `test_application_api.py`(writing 선언 잠금 14→15), `test_auth_api.py`(79/110→81/112), `test_purge_project_coverage.py`(주석); 프론트 `useGenerationJobs.test.ts`(+2), `DraftEditor.test.tsx`(+4), `WritingPanel.test.tsx`(+1), `App.test.tsx`(직교 요청 가로채기)
- 문서: `system-contract-sot.md` v1.8.82, `plans/chapter-scene-hierarchy-decisions.md` §2026-12-02, `CHANGELOG.md`, 이 로그, `HANDOFF.md` 기준선

## Issues found
- **진입 시 추가 요청이 순서 고정 테스트를 밀었다** — 문제: 처음엔 다음 장면 판정을 `listDrafts` 로 했더니 응답을 순서대로 소비하는 DraftEditor/App 테스트 62건이 밀렸다. 원인: 원고 목록 GET 은 이 파일들에서 다른 흐름(소스 점프·다음 장면 버튼)도 쓰는 요청이라 직교로 가로챌 수 없다. 해결: 판정을 서버로 옮겨 진행 중 job 과 한 응답(`draft-state`)으로 합쳤다 — 정책 판정이 서버 한 곳(`has_next_scene`)에만 있게 되는 이점도 있다. 결과: 기존 관례(scratch·budget 과 같은 직교 요청 가로채기)로 정리, 기존 셀 무변.
- **generate 409 는 이미 선언돼 있었다** — 처음 409 를 별도 선언으로 덧붙였으나 `_BILLABLE_400_404_502_504_CONFIG` 가 이미 409 를 포함했다(선언 잠금 셀이 확인). 중복을 되돌렸다.
- **기존 scratch 셀이 없는 원고 `d1` 로 start_next_unit 을 보냈다** — 새 정책 검사가 원고를 읽어 404 가 된다. 실제 장/장면을 만들어 보내도록 정정(검사 대상이 실제 원고라는 것이 계약이다).
- **절차 위반 1건(자가 보고)** — 테스트 독스트링 한 줄을 `sed -i` 로 고쳤다(/mnt/f 에서 금지된 제자리 편집). `git diff` 와 해당 파일 전수 실행으로 손상 없음을 확인했다.

## Decisions / User Decisions and Rationale
- **오너 결정(2026-12-02)**: 재진입 시 생성 중 확인 + 다음 장면 자동 생성(초안 상태) + 다음 장면이 있으면 금지(프론트 버튼 삭제 + 백엔드 차단). 근거: 오너가 "자동 생성에는 버전 말고 초안이라는 상태를 추가해야 한다"고 짚었다 — version 은 정본이라 다음 생성 문맥·내보내기·분석에 바로 쓰여, 검토 안 된 AI 글이 조용히 정본이 된다. 작업자가 낸 저장 위치 세 안(A 장면별 초안 칸 · B scratch 재사용 · C version 초안 표시) 중 **A** — 정본과 구조적으로 분리되는 유일한 안이고 C 는 최신 version 을 읽는 모든 곳을 걸러야 해 누락이 곧 사고다.
- **작업자 판단(오너 확인 대상)**: ① 보관된 뒤 장면은 금지에 세지 않는다(화면에 없는 장면이 생성을 막으면 풀 길이 없다). ② 동기 `short` 생성은 자동 생성하지 않는다 — 생성 뒤 Gate·자동 개선 루프가 본문을 바꿀 수 있어 생성 시점 본문으로 장면을 열면 최종 후보와 어긋난다(종전 버튼 흐름 유지). ③ 숨은 `writing/accept` 의 `start_next_unit` 에는 금지 검사를 넣지 않았다(화면에서 부르지 않는 통로, 2026-09-08 결정). ④ 장면을 여는 단계 실패는 job 실패가 아니다(무노동 무과금의 반대 방향 — 생성은 이미 성공했다).

## Verification

### 회귀
- 백엔드 전수(test-mongo ON): **3147 passed / 1 skipped / 4414 subtests · EXIT=0** (코드 커밋 `253d8aa` 370초, 기록 커밋 `87b53da` 재측정 380초 — 같은 수). skip 1 = live Chroma.
- 프론트: `npx tsc --noEmit` clean · `npx vitest run` **530 passed / 44 files** · `npm run build` 성공.

### 변이(커밋 `253d8aa` 위, 각 변이 후 `git checkout` 복원 · `git status --short` 공백 확인)

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `if next_exists:` → `if False and next_exists:`(409 제거) | `routers/writing.py` generate | `AutoNextSceneApiTest::test_start_next_unit_is_409_when_a_next_scene_exists` (short·long 두 subtest) |
| `and not scene.archived` 삭제(보관 장면도 막음, over-strict) | `core_sot/service.py::has_next_scene` | `HasNextSceneTest::test_an_archived_following_scene_does_not_block` · `OpenNextSceneDraftTest::test_archived_followers_are_pushed_behind_the_new_scene` · `AutoNextSceneApiTest::test_start_next_unit_from_the_last_scene_is_accepted` |
| `next_scene_draft_id = None`(워커가 장면을 안 엶) | `writing/generation_worker.py` | `AutoNextSceneTest::test_start_next_unit_opens_the_next_scene_with_the_text_as_a_draft` |
| `activeFromServer.length === 0` → `>= 0`(진입 시 job 복원 안 함) | `useGenerationJobs.ts` | `re-tracks a job still running on the server…` · DraftEditor `shows a job still running on the server when the scene is entered` |
| `&& props.nextSceneExists !== true` 삭제 | `WritingPanel.tsx` startingNextUnit | `removes the next-scene option and sends append when a next scene already exists` |
| `serverDraftText = false && …`(서버 초안 안 읽음) | `DraftEditor.tsx` | `opens a zero-version auto-opened scene with its server-held AI draft, unsaved` |

## Next steps
- 배포: 백엔드(앱·생성 워커)와 프론트를 함께 재배포해야 동작한다(이번 세션은 배포하지 않았다). 워커만 옛 코드면 자동 생성이 안 되고, 프론트만 새 코드면 `draft-state` 404 로 진입 복원·다음 장면 판정이 조용히 꺼진다(서버 409 는 앱 기준).
- 오너 확인 대상: 위 작업자 판단 ①~③.
- 오너 추가 요청(같은 날): 이어쓰기에 **현재 글 수정·보정** 기능 추가 — 대상 범위·수정 종류·결과 반영·문맥 사용을 정할 결정 브리프를 냈다(채팅). 결정 후 `docs/plans/` 에 기록하고 구현한다.
