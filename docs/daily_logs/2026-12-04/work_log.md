# 2026-12-04 작업 로그

## Goals

- 배포에서 다시 발생한 모델 호출 실패를 읽기 전용으로 진단한다.

## Completed work

- 생성 워커·게이트웨이 로그와 Mongo 생성 작업·호출 감사 메타데이터를 대조했다.
- [12월 3일 작업 로그](../2026-12-03/work_log.md)의 장애 및 배포 내역과 비교했다.

## Issues found

- 12월 4일 13:02:53 KST에 이어쓰기(`continue_scene`)가 `provider_error`로 실패했다. 요청은 `medium`(2,048토큰)이었고 `gemini-3.8-flash`의 출력은 감사 기록상 886토큰이었다. 게이트웨이는 HTTP 200을 반환했고 앱은 `finish_reason=length`인 결과를 거부했다.
- 12월 3일 08:53:40 KST에는 같은 모델의 글 수정(`revise_text`) 요청이 같은 종료 사유로 실패했다. 이후 배포된 8,000토큰 하한은 글 수정에 적용되며 이어쓰기는 요청 프리셋을 적용한다.
- 게이트웨이는 본문이 있는 응답을 반환하므로 이 요청은 빈 본문 폴백을 타지 않았다. 해당 모델은 배포 게이트웨이의 `LLAMA_NO_THINKING_MODELS` 목록 밖이다. 호출 감사로는 생각 토큰 수를 확인할 수 없다.

## Decisions

- 오너 요청에 따라 배포 점검은 기존 로그와 메타데이터 조회로 한정했다.

## Next steps

- 후속 수정 범위는 이번 점검에서 결정하지 않았다.

## A안 구현

- 오너는 모든 글 생성이 백그라운드에서 실행되는 A안을 선택하고 출력 예산을 15,000토큰으로 지정했다. 원고 8,000자 상한은 저장과 채택에 적용한다.
- 글 수정·이어쓰기·다음 장면 작성은 같은 상한으로 접수한다. 이어쓰기 분량 선택은 모델의 산문 길이 지시와 패드 표시를 결정한다. 이전에 실패한 잡은 재시도할 때 현재 출력 상한을 받는다.
- 코드와 생성 OpenAPI 계약을 갱신했다. 실제 배포 모델의 15,000토큰 요청 수용 여부는 배포 검증 항목이다.

### 검증

- 글 생성·워커·과금·HTTP 계약·원고 길이 회귀 340개와 하위 검사 907개 통과. 문서 검사 29개 통과. 생성 OpenAPI 타입을 다시 생성했고 프론트 빌드도 완료했다.
- 배포용 Compose 조합에서 앱과 생성 워커의 출력 상한이 모두 `15000`으로 해석되는 것을 확인했다.
- 과거 분량별 상한과 동기 경로를 참조하는 문서를 탐색했다. 당시 결정을 설명하는 기록은 보존했다. 현재 정본은 SoT v1.9.0이다.

| 변형 | 위치 | 실패한 검사 |
|---|---|---|
| 기본 출력 상한 `15_000 → 2048` | `services/application/app/env.py:52` | `WritingGenerationBudgetTest::test_every_length_enqueues_with_the_same_output_cap`의 생략·short·medium·long |
| 접수 시 저장하는 입력 예산을 출력 상한으로 대체 | `services/application/app/routers/writing.py:417` | 같은 네 요청의 입력 예산 512 검사 |

- 두 변형은 체크포인트 커밋의 임시 복사본에서 검증했다. 두 파일을 원복한 뒤 네 요청이 모두 통과했다.
- 프론트 전수는 44개 파일에서 539개 통과했다. 첫 실행에서 지연된 다음 장면 편집기 테스트는 단독과 전수 재실행에서 통과했다.
- 기존 과금 가드의 동기 호출 전제를 잡 접수와 워커 관측으로 갱신했다. 과금·관측의 집중 재검증 59개가 통과했다.
- 백엔드 전체 실행은 3,147개 통과, 1개 건너뜀, 2개 실패였다. 실패는 글 생성 접수 API에서 직접 모델 호출 범위를 찾는 검사와 삭제된 동기 관측 테스트를 가리키던 검사였다. 두 검사를 갱신한 뒤 글 생성·과금 묶음 82개와 하위 검사 154개가 모두 통과했다.

## 그룹 승인 524 진단과 비동기 잡 결정 브리프

### Goals

- 분석 페이지의 그룹 승인이 HTTP 524로 실패한 원인을 배포 호스트에서 읽기 전용으로 확인한다.
- 오너가 고른 비동기 잡 방향의 세부 결정 브리프를 작성한다.

### Issues found

- **문제**: 05:18:20 UTC에 시작한 그룹 승인(`cig:8971efe6…`, 멤버 2명)에서 브라우저는 524를, 앱 앞단 nginx는 499를 받았다.
- **원인**: 승인 API가 멤버마다 compare judge를 요청 안에서 순차 호출한다. 둘째 멤버 판정이 92초 걸렸고 응답을 파싱하지 못해 repair를 불렀다. repair는 187초 걸렸다. 그래서 프록시(Cloudflare) 상한 100초를 넘겼다. 같은 시각 gemini-3.8-flash는 키 4개 모두 `provider_unavailable`을 냈고, 약 350토큰짜리 판정도 90~250초가 걸렸다.
- **결과**: 서버는 연결이 끊긴 뒤에도 05:22:59까지 처리했다. seed 멤버는 승격됐다(`applied/create`, 정본 기억 `6b124d1c…725b`). 둘째 멤버는 repair 뒤에도 파싱에 실패해 `failed / InvalidJudgeResult`로 남았다(`llm_call_audits` `compare_judge` 2행: success 1, parse_error 1). 같은 revision으로 다시 승인하면 둘째 멤버만 재시도된다.
- **추가 발견**: 같은 날 05:11:43에 분석 실행(`POST …/analysis/jobs/{id}/run`)도 499를 냈다. 이 경로도 추출과 정체성 판정을 요청 안에서 실행한다.
- **확인하지 못한 것**: 감사 기록에 응답 본문이 없어 judge 출력이 두 번 연속 파싱에 실패한 이유는 확인하지 못했다.

### Decisions

- **오너 결정**: 동기 그룹 승인을 비동기 잡으로 전환한다. 진단 때 제시한 세 안은 a 비동기 잡, b judge 타임아웃 단축, c 프런트에서 524를 "처리 중"으로 표시였고 오너는 a를 골랐다. LLM 지연은 통제할 수 없고 단계별 진행 저장이 이미 있기 때문이다. 같은 원인으로 이미 v1.8.84(글 수정)와 v1.9.0(글 생성 전체)을 잡으로 옮긴 선례도 있다.
- 세부 갈래 D1 실행 위치·D2 API 모양·D3 실패 재시도·D4 진행 표시는 [`identity-group-approval-async-job-decisions.md`](../../plans/identity-group-approval-async-job-decisions.md)에 정리했다. 작업자 추천은 모두 A다. 전용 worker, POST 202와 그룹 키 진행 조회, 자동 재시도 없음, 검토함 안 폴링이다.
- 분석 실행의 동기 경로는 이번 범위에서 제외했다. 분석 잡은 이미 상태 모델이 있어 결정 갈래가 다르므로 별도 브리프로 다룬다.

### 검증

- 문서만 바꿨다. 브리프가 인용한 시각·지연·상태는 배포 호스트의 컨테이너 로그, `candidate_identity_group_approvals`, `llm_call_audits`에서 직접 읽은 값이다. 링크한 선례 문서 세 개와 SoT v1.8.84·v1.8.85·v1.9.0 항목이 존재하는 것을 확인했다.

### Next steps

- 오너가 D1~D4를 확정하면 구현 슬라이스에 착수하고, 같은 슬라이스에서 SoT를 개정한다(202 접수, 진행 조회 operation +1, 새 worker 서비스).

## 그룹 승인 비동기 잡 구현 (SoT v1.9.1)

### Goals

- 오너가 확정한 결정 브리프 D1~D4=A대로 그룹 승인을 비동기 잡으로 옮긴다.

### Decisions

- **오너 결정**: D1~D4 전부 추천안 A다. 전용 worker, POST 202와 그룹 키 진행 조회, 자동 재시도 없음, 검토함 안 폴링이다. 결정 근거는 브리프에 있다. 프록시 100초 상한이 LLM 지연(오늘 판정 1회 90~250초)과 맞지 않고, 같은 원인의 선례(v1.8.84·v1.9.0)가 이미 잡으로 옮겼다.
- 구현하며 브리프 서술과 달리 한 것 두 가지(브리프 "Owner decisions"에 기록):
  - 잡 상태를 진행 문서에 얹지 않고 별도 컬렉션 `candidate_identity_group_approval_jobs`에 뒀다. 잡만 있는 그룹을 진행 문서가 있는 그룹으로 읽으면 `approve_group`의 재구성 분기와 변경 계수가 달라진다. 같은 승인 진행 서비스가 소유해 project·탈퇴 파기 경로가 인자 변경 없이 잡 문서도 지운다.
  - 재방문 복원은 이 탭에서 접수한 그룹 하나를 sessionStorage에 기억하는 방식이다. 검토함을 열 때마다 그룹별 조회를 보내지 않기 위해서다. 다른 탭에서 접수한 승인은 다시 누르면 서버가 같은 활성 잡을 돌려준다.
- 워커 조립은 `create_app(include_product=False, include_admin=False)`에서 빌린다(`build_group_approval_runner`). 승인 패스가 쓰는 서비스 묶음 전체를 두 번째 조립으로 복제하면 배포에서만 갈리는 누락이 생길 수 있어서다.
- 과금은 생성 잡과 같은 축으로 워커가 한다. 202는 요청 경로에서 무과금이고, 패스가 끝나고 provider를 불렀을 때만 `identity_group_approve` 1회다. dedupe 키는 접수마다 새로 만드는 `request_id`다.
- lease 기본값은 900초다. 판정 1회가 250초까지 관측됐고 lease가 패스 전체를 덮어야 실행 중인 잡을 다른 claim이 가로채지 않는다.

### Completed work

- 백엔드
  - `analysis/identity_group_approvals.py`: 잡 모델(`GroupApprovalJob`·`GroupApprovalJobResult`·`GroupApprovalJobStatus`)과 저장 계약(`enqueue_job`·`get_job`·`claim_next_job`·`finish_job`)을 추가했다. 활성 잡이 있으면 재접수는 그 잡을 돌려주고, `finish_job`은 claim 시각이 같을 때만 쓴다.
  - `analysis/identity_group_approvals_mongo.py`: 잡 컬렉션(인덱스 2개: project, status+queued_at), 원자적 claim(`find_one_and_update`), 파기를 추가했다.
  - `analysis/identity_group_review.py`: 승인 패스 앞부분을 읽기 전용 `_plan_approval`로 분리했다. `request_approval`이 그것으로 404·409·503을 접수 전에 판정한 뒤 잡을 넣는다. 오케스트레이션 본문은 그대로다.
  - `analysis/identity_group_approval_runner.py`(신규): 잡을 claim해 `approve_group`을 돌린다. 감사 scope(`correlation_id`=group_id)·parse_error 재분류·활동 로그 1행·과금을 맡는다. 패스가 못 돈 사유는 잡 `error`로 남기고 예외를 밖으로 흘리지 않는다.
  - `routers/analysis.py`: POST approve는 202와 진행 상태를 반환한다. 새 `GET …/groups/{group_id}/approval`(owner, 무료)을 추가했다. operation 112→113.
  - `quota/enforcement.py`: `charge_completed_group_approval`·`GroupApprovalJobCharger`.
  - `scripts/identity_group_approval_worker.py`(신규)와 compose `identity_group_approval_worker` 서비스(Mongo·gateway만 의존)를 추가했다.
- 프런트
  - `api/client.ts`: `IdentityGroupApprovalState`·`getIdentityGroupApproval`을 추가했다.
  - `review/ReviewInbox.tsx`: 접수 직후 한 번, 이후 3초마다 조회한다. 진행 표시에 "진행: 반영 N건 / 후보 M건"을 보이고, 잡 오류는 사유별 문구로 알린 뒤 목록을 다시 읽는다. 재방문하면 sessionStorage 표식으로 이어 보인다.
  - OpenAPI 타입을 재생성했다.
- 문서: SoT v1.9.1, 브리프 결정 기록, plans 색인 상태, README 계약 버전, CHANGELOG, HANDOFF.

### 검증

- 백엔드 전체 3,162개 통과·1개 건너뜀·2개 실패였다. 실패는 operation tier 수(112→113)와 README 계약 버전 표기였고, 둘을 고친 뒤 해당 파일 174개가 통과했다.
- 실 Mongo(test-mongo) 잡 셀 6개(왕복·이중 접수 흡수·끝난 잡 재접수·lease claim·빼앗긴 lease·파기)가 통과했다.
- 프런트 전체 44개 파일 543개 통과, 빌드 완료.
- 변이는 체크포인트 커밋 뒤 하나씩 적용하고 `git checkout`으로 원복했다. 원복 후 매번 `git status`가 비어 있었다.

| 변이 | 위치 | 실패한 셀 |
|---|---|---|
| 인메모리 재접수가 활성 잡을 덮음(활성 검사 제거) | `identity_group_approvals.py` `enqueue_job` | `GroupApproveAsyncJobTest::test_resubmitting_an_active_job_does_not_queue_a_second_pass` |
| 과금 조건 `provider_calls > 0` → `>= 0` | `identity_group_approval_runner.py` `execute` | `GroupApproveAsyncJobTest::test_the_worker_charges_once_only_when_it_called_the_provider` |
| 과금 조건 `> 0` → `> 99`(과금 안 함) | 같은 줄 | 같은 셀 |
| Mongo 재접수 필터의 `$nin` 목록을 비움 | `identity_group_approvals_mongo.py` `enqueue_job` | `MongoCandidateIdentityGroupApprovalLiveRoundTripTest::test_an_active_job_absorbs_a_second_enqueue` |
| Mongo claim에서 lease 조건 제거 | 같은 파일 `claim_next_job` | `…LiveRoundTripTest::test_claim_takes_only_queued_or_lease_expired_jobs` |
| POST가 접수 뒤 패스를 요청 안에서 실행 | `routers/analysis.py` approve | `test_post_only_enqueues_and_the_worker_runs_the_pass` 외 9셀 |
| 프런트 첫 조회를 간격만큼 미룸(`polled = true`) | `ReviewInbox.tsx` `followApproval` | `follows a running approval until the worker finishes it` 외 5셀 |

### Next steps

- 분석 실행(`…/jobs/{id}/run`)의 동기 경로는 별도 브리프 대상이다(HANDOFF). → 아래 절에서 브리프·구현했다.

## 분석 실행 비동기 잡 — 결정 브리프와 구현 (SoT v1.9.2)

### Goals

- 분석 실행 경로도 그룹 승인처럼 프록시 100초 상한에서 벗어나게 한다. 오너 지시: "분석 실행 경로도 결정 브리프 작성해줘 수정할거 다 수정해야지".

### Issues found

- 배포 감사에 남은 분석 8건 중 7건이 LLM 시간(추출+정체성 판정)만으로 100초를 넘었다(월 평균 140·223·609·391초, 최대 682초). 오늘 05:11 분석은 nginx 499로 끊겼지만 서버는 05:21까지 추출 221초와 판정 4회를 끝냈다.
- 같은 날 05:18 그룹 승인이 위 분석의 판정이 끝나기 전에 시작됐다. 동기 경로에서도 "끝났다"는 신호가 사용자에게 닿지 못했기 때문이다.
- 화면이 실제로 부르는 동기 LLM 경로는 둘이다: 분석 버튼(`/run`)과 최종 저장(`/finalize`). 최종 저장은 저장이 끝났는데도 524를 그냥 오류로 보였다 — 이번 슬라이스에서 가장 해로운 증상이다.

### Decisions

- **오너 결정**: 브리프 `docs/plans/analysis-run-async-job-decisions.md` D1~D6 전부 추천안 A다(지시 "수정할거 다 수정해야지" — 추천대로 실행, 메모리 규칙 "브리프가 이미 답한 것을 되묻지 않는다"). D1 `/run`+최종 저장, D2 별도 실행 요청 컬렉션(`done`은 판정 뒤), D3 중단 잡은 `interrupted`로 닫고 사람이 재시도(쿨다운 없음, lease 1800초), D4 `/run` 202 + `GET …/jobs/{job_id}/run`, D5 저장은 동기·분석은 접수만, D6 워커가 요청의 리터럴·키·확인 여부 그대로 과금.
- 구현하며 브리프보다 더 정한 다섯 가지(브리프 "Owner decisions"에 기록): 실행 요청을 분석 저장소가 소유(파기 계약 무변), 활성 요청 없이 `running`에 멈춘 옛 잡도 `/run` 접수로 `interrupted`, 원고 payload에 `analysis_job_id` 추가(재방문 이어 기다리기의 열쇠), `/run` 선언에서 400·409·502 제거, 재방문 복원은 원고 분석 상태 `pending|running`일 때만.
- 이력 프로브 `docs/verifications/2026-09-01/repro_final_save_flow.py`는 동기 분석 계약을 잠근 그때의 기록이라 고치지 않았다. 같은 S1~S13을 새 계약으로 `tests/test_final_save_analysis.py`에 옮겼다.
- 폴링은 분석 패널(`AnalysisTrigger`) 한 곳이 맡는다. 편집기에 늘 마운트돼 있어서 분석 버튼·최종 저장·재방문을 한 경로로 덮는다. 524 특례(`AnalysisRunResponseDelayed`)는 지웠다 — `/run`이 즉시 답하므로 그 상태가 더는 없다.

### Completed work

- 백엔드
  - `analysis/models.py`: 실패 사유 `interrupted`, `AnalysisRunStatus`·`AnalysisRunCharge`·`AnalysisRunRequest`.
  - `analysis/repository.py`·`service.py`·`mongo_repository.py`: 실행 요청 저장 계약(`enqueue_run`·`get_run`·`claim_next_run`·`finish_run`)과 인메모리·Mongo 구현(컬렉션 `analysis_run_requests`, 인덱스 2개, 원자적 claim, claimed_at fencing, 파기). 서비스에 `request_run`·`get_run`·`claim_next_run`·`finish_run`·`mark_job_interrupted`(쿨다운 없음).
  - `analysis/run_worker.py`(신규): 요청을 claim해 `runner.run_job`을 감사 scope 안에서 돈다. `running` 잡은 `interrupted`로 닫고, runner가 잡에 남긴 실패는 삼키며, 잡을 닫지 못한 예외만 요청 `error`가 된다. 이번 실행이 잡을 성공시키고 provider를 불렀을 때만 과금한다.
  - `routers/analysis.py`: `/run` 202 접수, 새 `GET …/run`. operation 113→114. `routers/drafts.py`: 최종 저장은 저장 후 분석을 접수만 한다(쓰지 않게 된 `llm_call_audit` 인자 제거). 원고 payload `analysis_job_id`.
  - `quota/enforcement.py`: `charge_completed_analysis`·`AnalysisRunCharger`. `api/dependencies.py`: 입장 영수증을 차감 의도로 옮기는 `analysis_run_charge`.
  - `scripts/analysis_run_worker.py`(신규), compose `analysis_run_worker`(검색 백엔드 env, external·external-embedding override 항목 포함). Phase 2A 스모크 두 스크립트는 실행 완료를 기다리게 고쳤다.
- 프런트
  - `api/client.ts`: `AnalysisRunState`·`getAnalysisRun`, `analyzeVersion`은 접수 상태를 돌려준다. `AnalysisRunResponseDelayed` 제거.
  - `review/AnalysisTrigger.tsx`: 접수 뒤 첫 조회는 곧바로, 이후 3초 간격. `resumeJobId`로 진행 중인 분석을 이어서 기다린다. 중단·실행 실패 사유별 문장.
  - `drafts/DraftEditor.tsx`: 최종 저장은 저장 완료를 먼저 알리고("분석은 서버에서 진행 중"), 분석이 끝나면 완료·수동 필요 문장으로 바꾼다. OpenAPI 타입 재생성.
- 문서: SoT v1.9.2(변경 이력 행 + 분석 실행·실패 사유 계약 문단 보강), 브리프 상태·결정 기록, plans 색인, README 계약 버전, CHANGELOG, HANDOFF.

### 검증

- 백엔드 전체 3,197개 통과·1개 건너뜀(실 Mongo 셀 포함).
- 실 Mongo(test-mongo) 실행 요청 셀(왕복·활성 요청 흡수·끝난 요청 재접수·lease claim·빼앗긴 lease의 fencing·파기)이 `tests/test_analysis_run_async.py`에서 인메모리와 같은 계약으로 통과했다(파일 27개 셀).
- 프런트 전체 44개 파일 548개 통과, 빌드 완료.
- 변이는 체크포인트 커밋 뒤 하나씩 적용하고 `git checkout`으로 원복했다. 원복 후 매번 `git status`가 비어 있었다.

| 변이 | 위치 | 실패한 셀 |
|---|---|---|
| 실패한 실행도 과금(`succeeded_here` 조건 제거) | `analysis/run_worker.py` `execute` | `AnalysisRunWorkerTest::test_a_failed_analysis_is_done_on_the_job_and_not_charged` |
| `running` 잡을 `interrupted`로 닫지 않음 | 같은 함수 | `AnalysisRunWorkerTest::test_an_interrupted_job_is_closed_not_rerun_and_retryable_at_once` |
| `interrupted`에도 `failed_at`을 찍음(쿨다운) | `analysis/service.py` `mark_job_interrupted` | 같은 셀 |
| 실행 상태가 잡 종료를 요청보다 앞세움(판정 중인데 `done`) | `routers/analysis.py` `_analysis_run_state` | `AnalysisRunApiStateTest::test_the_run_state_stays_running_until_judging_ends` |
| POST가 끝난 잡도 다시 접수 | `routers/analysis.py` `/run` | `test_analysis_run_endpoint_replays_terminal_and_closes_stranded_running` |
| 최종 저장이 분석을 접수하지 않음 | `routers/drafts.py` finalize | `test_s1_s2_finalize_saves_now_and_analyses_in_the_worker` |
| 과금 다리가 `confirmed`를 버림 | `quota/enforcement.py` `AnalysisRunCharger` | `AnalysisRunChargerTest::test_confirmed_intent_is_a_new_row_and_plain_resend_folds` |
| 과금 리터럴을 `analysis_extract`로 고정 | 같은 곳 | `test_the_worker_charges_the_finalize_under_its_own_literal_and_key` |
| Mongo claim에서 lease 조건 제거 | `analysis/mongo_repository.py` `claim_next_run` | `MongoRunStoreLiveTest::test_claim_takes_only_queued_or_lease_expired_requests` |
| Mongo 재접수 필터의 `$nin` 제거 | 같은 파일 `enqueue_run` | `MongoRunStoreLiveTest::test_an_active_request_absorbs_a_second_enqueue` |
| 프런트: `queued`를 따라가지 않음 | `AnalysisTrigger.tsx` | follow 셀들 |
| 프런트: 첫 조회를 간격만큼 미룸 | 같은 파일 `follow` | 4셀 |
| 프런트: 재방문 이어 기다리기 끔 | 같은 파일 resume effect | 3셀 |
| 프런트: 최종 저장의 `pending` 분석을 완료로 취급 | `DraftEditor.tsx` finalize 분기 | `분석이 접수만 된 최종 저장: …` |
| 프런트: 분석 종료 후 알림을 바꾸지 않음 | `DraftEditor.tsx` `onStatusChange` | 같은 셀 |

- 처음 건 변이 둘은 잡히지 않았고 각각 처리했다.
  - 프런트 "`pending`을 완료로 취급"은 셀이 조회 응답을 곧바로 끝내 중간 상태를 보지 않았다. 조회를 붙잡아 "저장 완료·분석 진행 중" 문장을 먼저 확인하도록 셀을 강화했고, 다시 건 변이가 잡혔다.
  - 백엔드 "`failed_at=None` 덮어쓰기 제거"는 등가 변이였다. `failed_at`은 `mark_job_failed`만 찍으므로 동작이 같다. 실제로 `failed_at`을 찍는 변이로 다시 걸었고 잡혔다.

### Next steps

- 배포 서버에 반영하려면 오너 push 후 배포가 필요하다. 새 `analysis_run_worker` 서비스가 함께 떠야 분석이 실행된다.
