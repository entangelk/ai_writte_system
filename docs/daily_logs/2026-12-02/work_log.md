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
- 오너 추가 요청(같은 날)인 **현재 글 수정·보정**은 아래 두 번째 슬라이스로 시행했다.

---

# 슬라이스 2 — 현재 글 수정·보정(SoT v1.8.83)

## Goals
- 오너 요청: *"지금 이어쓰기에 보면 현재 글 수정은 없거든? 현재 글 수정 혹은 보정 같은 기능을 하나 더 추가해주면 좋겠어."*

## Decisions / User Decisions and Rationale
- 작업자가 네 축 브리프(범위·수정 종류·결과 반영·설정 참고)를 냈고 오너가 **D1=C**(선택 구간, 없으면 장면 전체)·**D2=A**(자유 지시만 — 작업자 추천 B 프리셋+자유 지시를 *"어차피 자유지시 들어간다고 하면 프리셋은 과기능일듯"* 으로 기각)·**D3=A**(원문·수정안 비교 → 편집기에 미저장 적용 → 사용자 저장)·**D4=A**(이어쓰기와 같은 문맥, 승인된 작품 기억 참고)를 골랐다. 기록: [`plans/scene-text-revision-decisions.md`](../../plans/scene-text-revision-decisions.md).
- 작업자 판단: 새 endpoint 대신 기존 generate 에 `task_type=revise_text` 를 더했다 — 과금·동기/비동기 분기·결과 패드·재진입 확인(슬라이스 1)을 그대로 쓰고 operation 이 늘지 않는다. 출력 프리셋은 서버가 원문 길이로 정한다(사용자가 고른 "분량"은 수정에 의미가 없다). 수정안에는 Gate·자기 보고를 돌리지 않는다(오너 브리프의 유예 항목, 유료 호출 절약).

## Completed work
- 백엔드: `writing/models.py`(`REVISE_TEXT`·`REPLACEMENT`·`WritingRequest.target_text`), `writing/prompt.py`(`writing_revise_text_v1` 템플릿 + `[ORIGINAL PASSAGE]` 조립), `writing/service.py`(템플릿 선택·검증·출력 종류·보고 생략, `seed_writing_template` 이 두 템플릿을 심음), `api/models.py`(요청 `target_text`·`target_start`, `_revise_output_length`), `routers/writing.py`(검증 400 · 프리셋 유도 · job/scratch 로 전달 · scratch 항목 키), `writing/generation_job*.py`·`scratch*.py`(필드 보존 + Mongo 매핑), `generation_worker.py`(프롬프트·scratch 로 전달).
- 프론트: `RevisionCompare.tsx`(신설 — 원문/수정안 나란히 + "본문에 적용"), `WritingPanel.tsx`("작업: 이어쓰기 / 현재 글 수정" 모드, 수정 모드에서 분량·다음 장면 입력 숨김, 대상 안내 문구, 동기 결과 비교 표시, 비동기 안내), `ScratchRecovery.tsx`(`replacement` 항목은 비교·적용), `DraftEditor.tsx`(편집기 선택 추적, 고칠 원문 계산, 적용 = 원문 위치 확인 → 유일 검색 대체 → 실패 시 적용 거부), `client.ts`, `styles.css`(`.revision-*`).
- 테스트: 백엔드 `test_writing.py::ReviseTextTest` 7(+6 subtest) · `test_writing_generation_worker.py::ReviseTextJobTest` 1 · Mongo 왕복 2(scratch·job) · scratch 키 셀 갱신. 프론트 WritingPanel 4 · DraftEditor 2 · ScratchRecovery 1 · `typeScale.test.ts` 이관 목록에 `.revision-text` 등재.
- 문서: SoT v1.8.83, 결정 문서 신설·인덱스 등재(계획 145/브리프 122), CHANGELOG, 이 로그.

## Issues found
- **타이포 이관 목록 가드** — 새 `.revision-text` 가 `--type-reading` 을 쓰자 `typeScale.test.ts` 의 "이관 목록 = 스타일시트 실제" 셀이 붉어졌다. 목록에 등재해 닫았다(가드가 의도대로 문 것).

## Verification
- 프론트: `tsc` clean · vitest **537 passed / 44 files** · build 성공.
- 백엔드 전수(test-mongo ON): **3157 passed / 1 skipped / 4421 subtests · EXIT=0**(코드 커밋 `11cc6f7`, 457초). skip 1 = live Chroma.

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `WRITING_REVISE_PROMPT_VERSION if revising` → `if False`(수정도 이어쓰기 템플릿) | `writing/service.py` | `ReviseTextTest::test_service_sends_the_original_and_returns_a_replacement_without_report` |
| `if revising:` → `if False:`(요청 프리셋을 그대로 씀) | `routers/writing.py` 프리셋 유도 | `ReviseTextTest::test_long_original_runs_as_a_background_job_carrying_the_target` · `test_short_original_is_revised_synchronously_and_kept_in_the_pad` |
| scratch.save 의 `target_text`·`target_start` 인자 삭제 | `writing/generation_worker.py` | `ReviseTextJobTest::test_worker_revises_the_target_and_keeps_it_on_the_pad_entry` |
| 적용이 본문 전체를 수정안으로 바꿈(`setRawText(replacement)`) | `DraftEditor.tsx::applyRevision` | DraftEditor `replaces only the selected passage and leaves the change unsaved` |
| 요청 `start` 를 항상 0 으로 | `WritingPanel.tsx::runRevise` | WritingPanel `sends the selected text as revise_text, skips the Gate, and applies the replacement` · DraftEditor `replaces only the selected passage…` |

(커밋 `11cc6f7` 위에서 하나씩 적용 → 해당 테스트 실행 → `git checkout` 복원 → `git status --short` 공백 확인. 처음 백엔드 셋을 한꺼번에 돌렸다가 셀 귀속이 섞여 하나씩 다시 돌렸다.)

## Next steps
- 배포 시 슬라이스 1과 함께 앱·워커·프론트를 같이 올린다(워커가 옛 코드면 비동기 수정 job 이 `continue_scene` 이 아니라 실패 — `task_type` 검증).
- 실사용에서 장면 전체 수정의 출력 잘림(`finish_reason=length`) 빈도를 본다. 잦으면 프리셋 유도 계수(2/3)를 조정한다.

---

# 배포 진단 — 현재 글 수정 첫 실사용 502(읽기 전용)

- 관측: 배포 후 오너가 현재 글 수정을 시험하자 오류. 배포 호스트(역할 별칭)의 코드는 `dc1baee`, 앱·워커·프론트 재기동 확인.
- 앱 로그: `POST …/writing/generate` 1건이 **502**(16:46:14 KST). 같은 요청의 LLM 호출 기록(`llm_call_audits`)은 둘 다 `success` — 문맥 검색 planner 는 gemma 가 4개 키 모두 `provider_unavailable` 이라 폴백 모델(flash-lite)로 3.8초, 수정 생성은 `gemma-4-31b-it` 로 **94초**·출력 **90토큰**. scratch 에는 아무것도 저장되지 않았다(성공 전 예외).
- 해석: 동기 생성 경로에서 provider 성공 뒤 502 가 나는 곳은 `WritingService.generate` 의 두 거부(빈 본문 · `finish_reason != "stop"`)뿐이다. 게이트웨이는 gemma 응답의 닫히지 않은 `<thought>` 를 빈 문자열로 바꾸므로(`client.py::_strip_thought_block`), 상류가 불안정한 순간에 사고 블록만 온 응답이 빈 본문으로 거부됐을 가능성이 가장 크다. **두 거부 중 어느 쪽인지는 단정할 수 없다** — 502 의 `detail` 이 서버 로그에 남지 않고, 화면은 5xx 를 일반 문구("AI 생성 중 오류")로만 보인다.
- 코드 변경 없음. 후속 후보(오너 결정 대기): 생성 경로의 provider 거부 사유를 서버 로그에 남기기 · 재시도로 재현 여부 확인.
- **재시도(16:50 KST) 진단 추가**: 화면은 Cloudflare **524**(원점 응답 100초 초과). 서버 기록상 같은 요청은 planner(gemma) **139초** → 생성(gemma) **115초·출력 0토큰** → 빈 본문 거부(502)로 끝났다 — 브라우저는 그보다 먼저 100초에서 끊겼다. 원인 둘: ① 짧은 원문의 수정은 **동기 경로**인데 planner+생성이 100초를 넘는다(Cloudflare 상한) ② gemma 가 불안정해(키 4개 `provider_unavailable` 반복) 빈 응답을 "성공"으로 돌려주고, 게이트웨이 폴백은 빈 응답에서는 다음 모델로 넘어가지 않는다.
- **지연 추세(`llm_call_audits` 일별 평균)**: 8월 말 planner 16초·생성 34초 → 9월 중순부터 planner 60~80초·생성 60~140초 → 오늘 planner 61초(최대 139)·생성 94초(최대 115). 새 기능이 느린 것이 아니라 상류 모델이 9월부터 느려졌고, 그간 주 경로(medium/long)가 비동기라 보이지 않았다. 수정 기능의 짧은 원문이 처음으로 동기 경로에서 이 지연을 드러냈다.

---

# 슬라이스 3 — 글 수정 항상 비동기 · 게이트웨이 빈 본문 폴백(SoT v1.8.84)

## Decisions / User Decisions and Rationale
- 진단 뒤 작업자가 A(글 수정은 항상 백그라운드)·B(빈 응답이면 예비 모델로 재시도)를 함께 권했고 오너가 *"응 둘다해"* 로 승인했다. 오너는 Cloudflare 100초 상한 자체도 손봐야 한다고 했다(*"일단 작업해줘"*) — 그 선택지는 이 슬라이스 뒤 별도 브리프로 낸다.
- 작업자 판단: B 는 빈 본문이면 **같은 모델의 다른 키가 아니라 다음 모델로** 넘어간다(키 회전은 한도 문제의 처방이고, 빈 본문은 모델 상태 문제다). 전 모델이 비면 마지막 빈 결과를 그대로 돌려준다 — 게이트웨이가 오류를 지어내지 않는 종전 계약 유지. 이어쓰기 `short` 동기 경로는 이번에 바꾸지 않았다(Gate·자동 개선 루프까지 동기라 비동기화는 범위가 크다 — Cloudflare 브리프에서 다룬다).

## Completed work
- `routers/writing.py`: `revising or output_length in (MEDIUM, LONG)` → 글 수정은 항상 202 job. 출력 상한은 원문 길이 프리셋 그대로.
- `services/llm_gateway/app/fallback.py`: 성공 결과의 `content.strip()` 이 비면 경고 로그(`llm fallback attempt returned empty content: key_index model finish_reason`) 후 다음 모델. 체인 종료·예산 소진 시 마지막 빈 결과 반환.
- 테스트: `test_writing.py` 짧은 원문 동기 셀 → `test_even_a_short_original_is_revised_in_the_background`(202·provider 미호출·short 상한) + `test_continue_scene_short_stays_synchronous`(over). `test_llm_fallback.py` +3(빈 본문 → 다음 모델 `a:m1 → a:m2` · 정상 답은 추가 시도 없음 · 전부 비면 빈 결과 반환).
- 문서: SoT v1.8.84, 결정 문서 계약 줄 정정, CHANGELOG, 이 로그.

## Verification

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `if result.content.strip():` → `if True:`(빈 본문도 성공) | `fallback.py` | `test_empty_content_moves_to_the_next_model` · `test_when_every_model_is_empty_the_last_empty_result_is_returned` |
| `break  # 다음 모델로` → `continue`(같은 모델 다음 키) | `fallback.py` | `test_empty_content_moves_to_the_next_model` |
| `revising or` 삭제(짧은 수정 동기 복귀) | `routers/writing.py` | `ReviseTextTest::test_even_a_short_original_is_revised_in_the_background` |

(커밋 `219a5fc` 위에서 하나씩, 각 뒤 `git checkout -- services` · `git status --short` 공백.)
- 백엔드 전수(test-mongo ON): **3161 passed / 1 skipped / 4421 subtests · EXIT=0**(코드 커밋 `219a5fc`, 400초; +4 passed = fallback 3 · 이어쓰기 short 동기 over 셀 1) · 프론트는 코드 무변(537 유지).

## Next steps
- 배포: 앱·생성 워커·**게이트웨이**를 함께 재기동해야 한다(게이트웨이는 오늘 처음 바뀌었다 — 그 컨테이너는 4주째 옛 이미지다).
- Cloudflare 100초 상한에 걸리는 남은 동기 경로(이어쓰기 short 의 생성→Gate→자동 개선, 분석 실행 등)의 처리 방향은 오너 결정 대기.

---

# 모델 체인 재편(설정) — 오너 결정

- 문제: gemma-4-31b-it 가 9월 중순부터 호출당 60~140초라 동기 경로가 프록시 100초 상한(524)에 걸린다. 작업자가 낸 Cloudflare 선택지 중 오너가 **1번(빠른 모델을 기본으로)** 을 골랐다.
- 오너 결정: 한도별 3단 체인 — ① 일 20회·TPM 250k 의 좋은 모델(Gemini 4 Hydrogen · 3.8 Flash · 3.6 Flash · 3 Flash) → ② 일 500회 lite(3.1 Flash Lite · 3.5 Flash Lite) → ③ gemma 31B.
- 작업자 조치: 배포 키로 구글 모델 목록을 읽기 전용 조회해 id 를 대조했다(키 값 미출력). 모두 있으나 **"Gemini 3 Flash" 는 `gemini-3-flash-preview` 만 존재**한다 — id 가 틀리면 404 → `REQUEST_REJECTED` 로 폴백 없이 즉시 실패하므로 그대로 둘 수 없다. 체인 값과 함정을 `.env.example` 에 기록했다. 오너가 **3 Flash 는 빼기**로 정했고, 서버 반영을 작업자에게 맡겼다(아래 배포 절).
- 알려진 낭비(후속 후보): 일 한도 소진도 429 라 `(키, 모델)` 이 60초만 쉰다 — 소진 뒤에도 1분마다 빠른 429 를 받고 다음 모델로 넘어간다. 게이트웨이가 429 본문(일 한도 여부)을 버리고 상태 코드만 보기 때문이다(`client.py` → `error_from_http_status`).

## 배포 반영 시도와 원복(작업자, 오너 승인)
- 오너가 서버 반영을 맡겨 배포 호스트 `.env` 를 백업(`.env.bak-20261202-models`) 뒤 `LLAMA_MODELS`·`LLAMA_DEFAULT_MODEL` 두 줄만 바꾸고 `application`·`gateway`·`generation_worker` 만 기존 이미지로 재생성했다(코드 push 는 작업자 권한 밖이라 이번 코드는 미배포).
- 확인 호출(출력 16토큰) 결과 **502**: 키 0 은 `provider_unavailable`(수요 폭주 503), 키 1 은 `provider_invalid_response` → 폴백 없이 즉시 실패. 모든 AI 호출이 이렇게 실패할 상태라 **약 3분 만에 `.env` 를 원복**하고 같은 세 서비스를 재생성했다(시도한 값은 `.env.tried-20261202-hydrogen` 에 보존). 원복 뒤 세 컨테이너 healthy·env 원값 확인.
- 원인(직접 호출 실측): `gemini-4-hydrogen` 은 생각 모델이라 출력 상한 16을 생각에 다 써 `message` 에 `content` 가 **없었다**(`finish=length`, completion 0). 게이트웨이 파서가 `content` 부재를 형식 오류로 처리 → `INVALID_RESPONSE`(재시도 불가) → 체인 중단. `reasoning_effort: "none"`(max_tokens 256)으로는 11.7초에 정상 답. 같은 시각 hydrogen·3.8 Flash 모두 수요 폭주 503 이 잦았다.

## 슬라이스 4 — 게이트웨이 생각 모델 대비(SoT v1.8.85)
- `client.py`: `content` 부재/null → 빈 문자열(형식 오류 아님). `no_thinking_models` 에 든 모델로 가는 `thinking=False` 요청(OpenAI 형식)에 `reasoning_effort: "none"`.
- `main.py`: env `LLAMA_NO_THINKING_MODELS` → 모든 키 슬롯 provider 에 전달. `docker-compose.yml` 게이트웨이 env 패스스루. `.env.example` 에 체인 예시·함정 기록(모델마다 수용 여부 확인 뒤 적을 것 — 거부 400 은 즉시 실패).
- 테스트: `test_llama_provider_client.py` +2(부재/null content = 빈 답 · 목록 모델에만 reasoning_effort) + 형식 오류 셀의 null 항목을 `42` 로 정정(계약 변경), `test_llm_provider_env.py` +1.

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `content = "" if raw_content is None else _string(raw_content)` → `_string(raw_content)` | `client.py::_parse_response` | `test_a_missing_or_null_content_is_an_empty_answer_not_a_format_error`(두 subtest) |
| 조건을 `if not thinking:` 로(목록 무시) | `client.py::generate` | `test_reasoning_is_switched_off_only_for_listed_models`(gemma subtest) |
| `no_thinking_models=` 전달 두 곳 삭제 | `main.py::_build_provider` | `test_no_thinking_models_reach_every_slot_and_default_to_none` |

- 백엔드 전수(test-mongo ON): **3164 passed / 1 skipped / 4426 subtests · EXIT=0**(코드 커밋 위, 399초; +3 passed · +5 subtests = 새 셀의 subtest).
- 다음: 오너가 push → 앱·생성 워커·게이트웨이 재배포 → `.env` 에 체인 + `LLAMA_NO_THINKING_MODELS` 적용. **목록에 넣을 모델은 하나씩 실제 호출로 `reasoning_effort: "none"` 수용을 확인한 뒤** 넣는다(오늘 확인된 것은 hydrogen 하나 — 3.8 Flash 는 503 이라 미확인).

## 배포 2차 — 체인 적용(Hydrogen 제외, 오너 결정)
- 오너가 push(`771b280`)했고 *"하이드로젠 빼고 다시"*, *"실서버는 걱정하지 말고 테스트해도 돼"* 로 맡겼다. 배포 호스트에서 `git pull` → `app`·`gateway` 이미지 재빌드 → `application`·`admin`·`worker`·`generation_worker`·`withdrawal_worker`·`gateway` 재생성(오늘 코드 전부 반영 — 글 수정 비동기·빈 본문 폴백·content 부재=빈 답·no-thinking 목록).
- 모델별 `reasoning_effort: "none"` 수용 실측(직접 호출, 출력 256): 3.6 Flash **수용**(30초) · 3.1 Flash Lite **수용**(2.8초) · 3.5 Flash Lite **400 거부** · gemma **400 거부**("Thinking budget is not supported") · 3.8 Flash 는 키 4개 모두 503 이라 **미확인**.
- 적용 값(백업 `.env.bak-20261202-chain2`): `LLAMA_MODELS=gemini-3.8-flash,gemini-3.6-flash,gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemma-4-31b-it` · `LLAMA_DEFAULT_MODEL=gemini-3.8-flash` · `LLAMA_NO_THINKING_MODELS=gemini-3.6-flash,gemini-3.1-flash-lite`(확인된 둘만 — 미확인 3.8 은 넣지 않는다: 거부 400 은 즉시 실패, 넣지 않으면 최악이 빈 답 → 다음 모델).
- 게이트웨이 경유 확인(수정 지시 프롬프트, 출력 1024, thinking=False): 2회 모두 성공했으나 **141초·185초** — 3.8 Flash 즉시 503 ×4 → 3.6 Flash 가 답했다(느림). 같은 요청을 3.1 Lite 우선으로 보내면 38초(몇 분 전 2.8초). 구글 쪽 부하 시간대로 보인다.
- 남은 위험: 동기 경로(이어쓰기 short·Gate·채택·분석 실행 등)는 이 지연이면 여전히 프록시 100초에 걸릴 수 있다. 글 수정은 비동기라 영향 없음.
- **체인 3차(오너 결정)**: *"느린 모델을 최종으로 해서 그냥 마지막에 쓰고"* — 폴백은 실패(503·429·빈 답)에서만 넘어가고 **느림에서는 넘어가지 않는다**는 점(느린 3.6 Flash 가 일 한도 소진까지 계속 응답)을 짚은 뒤, 3.6 Flash 를 lite 뒤·gemma 앞으로 옮겼다(백업 `.env.bak-20261202-chain3`, 게이트웨이만 재생성): `gemini-3.8-flash,gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.6-flash,gemma-4-31b-it`. 붐비는 시간 대책·모델별 시도 시간 상한은 오너가 불필요로 판단(일 20회 한도가 금방 소진된다). 확인 호출 2회: 3.8 Flash 503 → 3.1 Lite 가 **65초·20초**에 답(종전 141·185초).
