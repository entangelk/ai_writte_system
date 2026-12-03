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
