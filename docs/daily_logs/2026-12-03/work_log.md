# 2026-12-03 작업 로그

# 배포 진단 — 글 수정 "백그라운드 생성 실패: 생성 모델 호출에 실패했습니다"(읽기 전용)

## Goals
- 오너가 어제 만든 현재 글 수정을 배포에서 시험하다 받은 오류의 원인 확인.

## Issues found
- 화면 문구는 job `failure_reason=provider_error` 의 프론트 표기다(`GenerationPad.tsx`).
- 배포 호스트(역할 별칭) Mongo `writing_generation_jobs` 의 해당 job: `task_type=revise_text` · `output_length=short` · `max_output_tokens=1024` · 원문 1237자 · `failure_detail="provider finished without completing the generation: finish_reason='length'"`(23:50 UTC 생성 → 23:53 실패).
- 같은 요청의 `llm_call_audits`: planner `gemini-3.8-flash` 130초 성공 · 생성 `gemini-3.8-flash` 67초, **출력 39토큰**, 상한 1024. 게이트웨이 로그는 3.8 Flash 키별 503 뒤 같은 모델의 다른 키가 200 으로 답한 것만 보인다.
- 해석: 원문 길이 규칙(`글자수×2/3` → 825 ≤ 1024 → `short`)이 1024 를 줬고, 3.8 Flash 는 생각 모델인데 `LLAMA_NO_THINKING_MODELS` 에 없다(어제 `reasoning_effort: "none"` 수용을 확인하지 못해 뺐다). 상한 대부분을 생각에 쓰고 보이는 출력 39토큰에서 `length` 로 멈췄다 — 빈 답이 아니라서 게이트웨이 빈 본문 폴백(v1.8.84)도 타지 않았고, 앱이 `finish_reason != "stop"` 으로 거부했다.
- 직접 확인 시도: 배포 키로 3.8 Flash 를 직접 호출해 생각 토큰 사용량과 `reasoning_effort: "none"` 수용 여부를 재려 했으나 키 4개 모두 503(수요 폭주)이라 **미확인**.

---

# 슬라이스 — 글 수정 출력 상한 최대(SoT v1.8.86)

## Decisions / User Decisions and Rationale
- 오너: *"토큰 상한이 너무 낮은거 아냐? 토큰 상향 최대치로 올려놔봐."* — 작업자는 "최대치"를 시스템 프리셋의 최대(`long`, 기본 4096)로 읽었다. 글 수정은 원문 길이·요청 `output_length` 와 무관하게 항상 `long` 이다. 이어쓰기 프리셋은 손대지 않았다(요청 범위 밖). 프리셋 값 자체(`WRITING_OUTPUT_LENGTH_LONG`)는 compose 가 넘기지 않아 env 만으로는 못 올린다.
- 과금은 요청 1건 그대로라 상한을 올려도 사용자 비용은 같다. 모델 쪽은 출력이 길어질 수 있는 만큼 지연이 늘 수 있으나 글 수정은 비동기 job 이라 프록시 100초 제한과 무관하다.

## Completed work
- `routers/writing.py`: `revising` 이면 `output_length = OutputLength.LONG`. `api/models.py::_revise_output_length` 삭제(고아).
- `tests/test_writing.py`: 원문 길이 프리셋 셀 삭제(규칙 폐기) · 짧은 원문 셀이 요청 `short` 를 보내도 `long`/4096 인지 확인 · 긴 원문 셀 기대값 `medium` → `long`.
- `WritingPanel.tsx` 주석 두 곳(원문 길이로 정한다 → 서버가 정한다), SoT v1.8.86, 결정 문서 계약 줄, README 버전, CHANGELOG, 이 로그.

## Verification
- `tests/test_writing.py` 86 passed / 30 subtests.
- 백엔드 전수(test-mongo ON): **3163 passed / 1 skipped / 4427 subtests · EXIT=0**(코드 커밋 `a511f9a`, 400초; −1 passed = 원문 길이 프리셋 셀 삭제 · +1 subtest = 전수 도중 생긴 이 work_log 파일). HANDOFF·README 기준선 갱신.

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `OutputLength.LONG` → `OutputLength.MEDIUM` | `routers/writing.py` 글 수정 프리셋 | `ReviseTextTest::test_even_a_short_original_is_revised_in_the_background` · `test_long_original_runs_as_a_background_job_carrying_the_target` |
| `if revising:` → `if False:`(요청 프리셋을 그대로 씀) | 같은 자리 | 같은 두 셀 |

(커밋 `a511f9a` 위에서 하나씩, 각 뒤 `git checkout --` · `git status --short` 공백.)

## 배포(작업자, 오너 요청)
- 오너 push(`7a7d831`) 뒤 배포 호스트에서 `git pull --ff-only` → `app` 이미지 재빌드 → 같은 이미지를 쓰는 `application`·`admin`·`worker`·`generation_worker`·`withdrawal_worker` 재생성(`--no-deps`). 게이트웨이·프론트는 그대로(프론트 변경은 주석뿐).
- 확인: 앱·admin healthy, 생성 워커 루프 재개, 컨테이너 안 `routers/writing.py` 에 `output_length = OutputLength.LONG` 존재.

## Next steps
- 4096 도 생각 토큰이 크면 장면 전체(최대 6000자 ≈ 4000토큰) 수정에서는 잘릴 수 있다. 근본 처방은 3.8 Flash 의 `reasoning_effort: "none"` 수용을 확인해 `LLAMA_NO_THINKING_MODELS` 에 넣는 것 — 503 이 풀린 시간에 재측정.

---

# 슬라이스 — 원고 본문 상한 8000자(SoT v1.8.87)

## Goals
- 오너: *"본문 크기가 6000자 제한이잖아. 내가 여러 글들을 보니까 보통 7~8천자까지 한화에 쓰더라고. 우리도 8000자 제한으로 하면 좋을꺼같아서."*

## Decisions / User Decisions and Rationale
- 오너 결정: 원고 본문 상한 **8000자**. 대가(8000자 ≈ 4,706 tok = 문맥 예산 8192 의 ~57%, 6000자 때 ~43%)는 상수 주석·SoT 에 기록했다 — 6000 상향 때와 같은 축의 트레이드오프다.
- 작업자 판단(결정의 귀결이라 함께 시행):
  - **약관 제5조 1항** 수를 8,000자로(정본·프론트 사본 둘 다). 약관 버전 `1.1` 은 올리지 않았다 — 회원에게 유리한 완화이고, 6,000 정정(`b23f689`) 때도 버전을 올리지 않았다.
  - **글 수정 출력 상한**: 장면 전체(최대 8000자 ≈ 4,706 tok) 수정안은 long(4096)으로는 생각 토큰 없이도 잘린다 — 오늘 아침 고친 바로 그 실패다. `revise_text` 의 출력 상한을 `max(long 프리셋, 원고 상한 글자수)` 로 했다(기본 8000 토큰 ≈ 본문의 1.7배, 생각 여유). 이어쓰기 프리셋은 무변.
  - 장면 메모 상한 12000 은 오너가 정한 값이라 그대로(배수 2 → 1.5, 주석만 갱신).
- 배포 `.env` 와 compose 에 `DRAFT_RAW_TEXT_MAX_CHARS` 가 없어(실측) 코드 기본값이 곧 배포값이다.

## Completed work
- `env.py::DRAFT_RAW_TEXT_MAX_CHARS` 8000 · `tokenEstimate.ts::RAW_TEXT_MAX_CHARS` 8000(경고 90% = 7,200자) · `routers/writing.py` 글 수정 출력 상한 바닥 · `core_sot/service.py` 메모 배수 주석.
- 약관(`docs/legal/terms-of-service-draft.md` · `frontend/src/legal/terms-of-service.md`) 제5조 1항, `service-policy-contract.md` 표.
- 테스트: `test_draft_raw_text_limit.py` 경계 리터럴 6000/6001/5997 → 8000/8001/7997 · `test_writing.py` 글 수정 job `max_output_tokens` 4096 → 8000 · `test_scene_notes.py` 독스트링 · `DraftEditor.test.tsx` 경계 리터럴(5,900/6,100/6,001 → 7,900/8,100/8,001).
- 문서: SoT v1.8.87, 결정 문서, README 버전, CHANGELOG, 이 로그.

## Verification
- 지목 실행: 백엔드 4파일 131 passed / 105 subtests · 프론트 DraftEditor+legal 90 passed.

| 변이 diff | 위치 | 재실패 셀 |
|---|---|---|
| `DRAFT_RAW_TEXT_MAX_CHARS = 8000` → `6000` | `env.py` | `SaveEndpointLimitTest::test_exactly_at_the_limit_saves` · `test_one_over_the_limit_is_rejected` · `AcceptRawTextLimitTest::test_append_composed_exactly_at_the_limit_passes` · `test_start_next_unit_seed_past_the_limit_fails_before_any_provider_call` · `ReviseTextTest::test_even_a_short_original_is_revised_in_the_background` · `ServicePolicyContractTest::test_every_stated_number_matches_the_constant_it_cites`(SUBFAIL 원고 유닛 본문 상한) · `LegalDraftCoverageTest::test_the_length_limits_in_the_terms_match_the_constants` |
| 글 수정 바닥 줄 → `pass`(under) | `routers/writing.py` | `ReviseTextTest::test_even_a_short_original_is_revised_in_the_background` |
| 바닥 조건 `if revising:` → `if True:`(over — 이어쓰기에도 적용) | 같은 자리 | `WritingOutputLengthPresetTest` 4셀(`test_default_preset_is_short_1024` · `test_preset_is_independent_of_input_max_tokens` · `test_presets_map_to_confirmed_tokens` · `test_short_preset_override_reaches_generation`) |
| `RAW_TEXT_MAX_CHARS = 8000` → `6000` | `tokenEstimate.ts` | DraftEditor `warns as the body approaches the limit` · `keeps save disabled for a body already past the limit` |

(커밋 `622acc1` 위에서 하나씩, 각 뒤 `git checkout --` · `git status --short` 공백.)
- 백엔드 전수(test-mongo ON, 코드 커밋 `622acc1`): **1 failed** / 3162 passed / 1 skipped / 4427 subtests — 실패는 `test_final_save_analysis.py::test_final_save_analysis_contract_s1_to_s13`(S9). 검증 프로브 `docs/verifications/2026-09-01/repro_final_save_flow.py` 가 초과 본문을 `"가" * 6001` 리터럴로 들고 있어 8000 상한에선 유효 바디 → 409 가 됐다. 6000 상향 때와 같은 방식으로 8001 로 고쳤고(주석에 이력), 재실행 통과. 따라서 기준선은 **3163 / 1 / 4427 무변**. 패턴 스윕: 남은 `6001` 리터럴 없음.
- 프론트: `tsc` clean · vitest **537 passed / 44 files**(경계 리터럴만 바뀌어 수 무변).
- HANDOFF 길이 상한 줄·프론트 상수 미동기화 부채 행을 8000 으로 갱신.

## Next steps
- 배포: 오너 push 뒤 앱 이미지 재빌드·재생성 **+ 프론트 재빌드**(상수·약관 사본이 프론트에 있다).

## 배포(작업자, 오너 요청)
- 오너 push(`8e02718`) 뒤 배포 호스트에서 `git pull --ff-only` → `app`·`frontend` 이미지 재빌드 → `application`·`admin`·`worker`·`generation_worker`·`withdrawal_worker`·`frontend` 재생성(`--no-deps`). 게이트웨이 무변.
- 확인: 앱·admin·프론트 healthy · 앱 컨테이너의 `draft_raw_text_max_chars()` = **8000** · 프론트 번들에 약관 페이지 "8,000자"(LegalPage 청크)와 진입 번들의 새 상수가 실렸다.
