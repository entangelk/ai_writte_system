# Decision brief — 그룹 승인을 비동기 잡으로

상태: `구현 완료 — D1~D4 전부 A 채택(2026-12-04 오너), SoT v1.9.1`
정본 연결: [`../system-contract-sot.md`](../system-contract-sot.md) (v1.9.0 — **본 슬라이스가 개정을 요구함**), [`pending-candidate-identity-grouping-slice5-approval-orchestration-decisions.md`](pending-candidate-identity-grouping-slice5-approval-orchestration-decisions.md) (Slice 5 — 그룹 승인 오케스트레이션), [`async-generation-pad-decisions.md`](async-generation-pad-decisions.md) (비동기 잡 선례)
작성: 2026-12-04

## Owner decisions — 2026-12-04

- **D1~D4 전부 추천안 A로 결정했다**(오너: "추천대로 전부 A로 진행"). 전용 worker, POST 202와 그룹 키 진행 조회, 자동 재시도 없음, 검토함 안 폴링이다.
- 구현하면서 아래 두 가지를 이 문서의 서술과 다르게 했다. 결정의 뜻은 그대로다.
  1. **잡 상태는 진행 문서에 얹지 않고 별도 컬렉션(`candidate_identity_group_approval_jobs`)에 둔다.** 잡만 있는 그룹을 "진행 문서가 있는 그룹"으로 읽으면 `approve_group`의 재구성 분기(`reconcile`)와 변경 계수가 달라진다. 컬렉션은 기존 승인 진행 서비스가 함께 소유한다. 그래서 project 파기와 탈퇴 파기 경로를 새 인자 없이 그대로 탄다.
  2. **"화면을 떠났다 돌아와도 복원"은 이 탭에서 접수한 그룹 하나를 sessionStorage에 기억해서 한다.** 검토함을 열 때마다 그룹마다 조회를 보내지 않으려는 것이다. 다른 탭이나 기기에서 접수한 승인은 다시 누르면 서버가 같은 활성 잡을 돌려주므로 이어서 볼 수 있다.

## Decision needed

`POST /projects/{pid}/analysis/review-inbox/groups/{group_id}/approve`는 멤버마다 compare judge LLM을 **HTTP 요청 안에서 순차 호출**한다. 오늘 LLM 지연(판정 1회 92초 + repair 187초) 때문에 프록시(Cloudflare) 응답 한도 100초를 넘었고 사용자는 **524**를 받았다. 오너는 이 경로를 **비동기 잡으로 옮긴다**는 방향을 정했다(진단 시점에 제시한 a·b·c 중 a). 다만 잡의 실행 위치, API 모양, 실패 재시도, 진행 표시 범위는 기존 선례에서 하나로 유도되지 않는다. 아래 D1~D4가 그 갈래다.

## 배경 — 2026-12-04 배포 사건 (UTC)

| 시각 | 사건 |
|---|---|
| 05:18:20 | 그룹 승인 시작(멤버 2명). 첫 멤버를 seed로 승격했다(`applied/create`). 진행 문서 생성 |
| 05:18:20 → 05:19:52 | 둘째 멤버의 compare judge 1회차가 92초 걸렸다. 응답은 파싱하지 못했다 |
| 05:19:52 → 05:22:59 | repair 재호출이 187초 걸렸고 역시 파싱에 실패했다(`InvalidJudgeResult`) |
| ~05:20 | 100초 상한에서 프록시가 연결을 끊었다. 브라우저는 **524**, 앱 앞단 nginx는 **499**를 기록했다 |
| 05:22:59 | 서버가 끝까지 처리했다. 둘째 멤버 step은 `failed / InvalidJudgeResult`이고 응답을 받을 사람은 없었다 |

관찰한 사실:

- **서버는 끊긴 뒤에도 처리를 계속했다.** 결과는 진행 문서(`candidate_identity_group_approvals`)와 감사 기록에만 남았다. 사용자는 524만 보고 무엇이 반영됐는지 알 수 없었다.
- **이 경로는 원래 한도 근처에 있었다.** 2026-10-05 그룹 승인 1건은 진행 문서 기준으로 약 103초가 걸렸다.
- **LLM 지연은 우리가 통제할 수 없다.** 같은 시각 gemini-3.8-flash는 키 4개 모두에서 `provider_unavailable`을 냈다. 약 350토큰짜리 판정 1회도 90~250초가 걸렸다. v1.8.84 기록의 지연 추세(9월 중순 이후 호출당 60~140초)도 같은 방향이다.
- **같은 원인의 선례가 있다.** v1.8.84는 현재 글 수정이 동기 경로에서 같은 524로 실패해 202 잡으로 옮겼다. v1.9.0은 글 생성 전체를 백그라운드로 옮겼다.

## 계획·선례가 이미 묶은 것 (브리프 밖 — 그대로 시행)

- **오케스트레이션 리터럴은 Slice 5 그대로 둔다.** 대상은 D1=A(revision이 멱등 키)·D2=A(첫 실패에서 step을 `failed`로 두고 패스를 종료)·D3·D4 그리고 step 상태 다섯 값 `pending|applied|conflict|failed|skipped`다. 이번 슬라이스는 **어디서 실행하느냐**만 바꾸고 **무엇을 하느냐**는 바꾸지 않는다. `approve_group()` 서비스 본문은 재사용한다.
- **동기로 남는 검사:** 404(그룹 없음·closed), 409(revision 불일치), 503(judge 미구성), 과금 시행(`_REQUIRE_PROJECT_OWNER_BILLABLE`). 이 검사들은 LLM 없이 즉시 판정되므로 접수 시점에 응답한다. 잡이 할 일이 없는 요청을 큐에 넣지 않는다.
- **활동 로그는 모양을 바꾸지 않는다.** `identity_group_approved` 1행, `after`=`applied=N, conflict=M, skipped=K`, 변경이 1건 이상일 때만 남긴다. 다만 기록 시점은 잡 완료로 옮긴다. 그래서 잡이 요청자의 `actor_user_id`를 보존해야 한다.
- **LLM 감사 상관축은 그대로 `correlation_id=group_id`다.** `llm_call_scope`는 잡 실행부로 옮긴다. 마지막 step이 `InvalidJudgeResult`이면 parse_error로 재분류하는 규칙도 함께 옮긴다.
- **잡 claim은 생성 잡과 같은 원자적 프리미티브를 쓴다.** `find_one_and_update`로 PENDING 또는 lease가 만료된 RUNNING을 RUNNING으로 옮긴다(`generation_job_mongo.py`). 배포 재시작으로 중단된 잡은 lease가 만료되면 다시 집어진다. 진행 문서가 step마다 저장되므로 이미 `applied`인 멤버는 다시 실행하지 않는다.

## D1. 실행 위치

| 선택지 | 설명 | 장점 | 단점 |
|---|---|---|---|
| **A. 전용 worker 컨테이너 (권장)** | 기존 진행 문서에 잡 상태(`job_status`·`claimed_at`·`requested_by`)를 얹는다. 새 `identity_group_approval_worker.py --loop`가 claim해서 실행한다. compose 서비스를 하나 추가하고 이미지는 application 이미지를 공유한다 | 생성(`generation_worker`)·탈퇴(`withdrawal_worker`) 선례와 같은 모양이다. "수명 주기가 다르면 별도 루프"라는 생성 워커 docstring 원칙과도 맞는다. 배포 재시작에도 살아남는다. application 요청 처리와 LLM 대기가 분리된다 | compose 서비스와 컨테이너가 1개 늘어난다(유휴 폴링 비용). worker용 collaborator builder를 새로 만들어야 한다(메모리·분석·후보 검토·judge·outbox) |
| B. 기존 `generation_worker`에 두 번째 큐 | 같은 프로세스가 생성 잡과 승인 잡을 번갈아 claim한다 | 컨테이너가 늘지 않는다 | 두 수명 주기가 한 루프에 묶인다. 긴 생성 잡 뒤에 승인이 줄을 선다(같은 LLM 지연이 대기열로 바뀐다). 생성 워커의 기존 원칙과 어긋난다 |
| C. application 프로세스 내 백그라운드 태스크 | POST가 `asyncio` 태스크를 띄우고 202를 반환한다. worker는 없다 | 가장 작다. 새 컨테이너·builder가 필요 없다 | 배포마다 진행 중인 태스크가 죽는다(사건 당일에도 앱 컨테이너가 04:44경 재배포로 재시작됐다). 결국 lease와 재개 규칙이 필요해 A의 절반을 다시 만든다. 다중 인스턴스에서 중복 실행을 막을 수단이 없다 |

추천: **A.** 1인 로컬 단계라도 배포 재시작은 잦고, 끊긴 승인이 "running"으로 굳는 것이 바로 오늘 겪은 혼란의 원형이다. 생성·탈퇴 워커가 이미 같은 모양이라 운영 지식도 새로 늘지 않는다.

## D2. API 모양

| 선택지 | 설명 | 장점 | 단점 |
|---|---|---|---|
| **A. POST 202 + 그룹 키 진행 조회 (권장)** | 기존 POST approve는 검사 통과 후 `202`와 진행 상태 스냅샷을 반환한다. 새 `GET …/review-inbox/groups/{group_id}/approval`이 잡 상태와 steps를 돌려준다. 잡 id는 따로 두지 않고 `group_id`가 키다(진행 문서가 이미 그룹당 1문서) | 진행 문서와 1:1이다. 새 식별자가 없다. 같은 revision으로 다시 POST하면 실행 중인 잡의 상태를 그대로 돌려준다(이중 접수 없음, Slice 5 D1=A와 같은 면) | operation이 1개 늘고 OpenAPI 잠금 목록에 등재해야 한다. 동기 200 응답을 기대하던 계약과 테스트를 바꿔야 한다 |
| B. POST 202 + 기존 `GET review-inbox`에 진행 필드 | 그룹 항목에 `approval: {status, steps}`를 싣는다 | operation이 늘지 않는다. 검토함 새로고침만으로 상태가 보인다 | 폴링할 때마다 검토함 전체를 읽는다. 검토함 payload 계약이 커진다 |
| C. generation-jobs식 별도 잡 리소스 | 승인 잡마다 `job_id`를 발급하고 `GET …/approval-jobs/{job_id}`로 조회한다 | 생성 잡 API와 대칭이다 | 그룹당 진행 문서 1개라는 기존 저장 모양과 식별자가 둘로 갈린다. 재시도 이력처럼 이번에 필요 없는 것까지 열린다 |

추천: **A.** 진행 문서가 이미 잡 상태의 대부분을 갖고 있다. 키도 `group_id` 하나로 충분하다.

## D3. 실패 뒤 재시도

| 선택지 | 설명 | 장점 | 단점 |
|---|---|---|---|
| **A. 자동 재시도 없음 (권장)** | Slice 5 D2=A를 그대로 따른다. 첫 실패에서 패스를 종료하고 잡은 `done`이 된다. step에 `failed`가 보이면 사용자가 다시 승인을 누른다. 이때 `applied`는 건너뛰고 failed·pending만 실행한다 | 기존 계약 그대로다. 상위 모델 일 20회 한도(v1.8.85 체인 재편)를 판정 실패 반복에 태우지 않는다. 사람이 실패를 보고 판단한다 | 일시 장애에도 사람이 다시 눌러야 한다 |
| B. worker가 bounded 자동 재시도 | `provider_error`만 N회 backoff 재시도한다. `InvalidJudgeResult`는 즉시 종료한다 | 일시 장애를 스스로 넘긴다 | 한도가 작은 상위 모델을 백그라운드에서 소모한다. 재시도 상태 리터럴(attempt·next_at)을 새로 정해야 한다 |

추천: **A.** 오늘의 실패는 `InvalidJudgeResult`(파싱 실패)여서 B를 택했어도 재시도하지 않는 종류다. 재시도는 실사용에서 필요가 드러날 때 연다.

## D4. 진행 표시 범위 (프런트)

| 선택지 | 설명 | 장점 | 단점 |
|---|---|---|---|
| **A. 검토함 화면 안 폴링 (권장)** | 승인 후 해당 그룹 행에 "승인 진행 중"과 step별 상태를 표시하고, 수 초 간격으로 D2의 GET을 폴링한다. 화면을 떠났다 돌아와도 서버 상태로 복원한다 | 기존 `GroupApprovalProgress`(경과 시간 안내)를 서버 상태 기반으로 바꾸는 정도에서 끝난다. 524가 날 구조 자체가 사라진다 | 다른 화면에서는 완료 알림이 없다 |
| B. 전역 알림까지 | 생성 패드처럼 어느 화면에서든 완료 토스트를 띄운다 | 다른 작업을 하며 기다릴 수 있다 | 전역 폴링이나 구독 기반이 필요하다. 그룹 승인 빈도에 비해 과하다 |

추천: **A.**

## 후속 고려 (열어 둘 문)

- **잡 상태 리터럴은 일반적으로 둔다.** `queued|running|done`과 step 상태를 분리해 두면, D3-B 자동 재시도를 나중에 열어도 step 리터럴은 바뀌지 않는다.
- **실행 중 revision 변동.** 잡이 대기하는 사이 분석 실행이 그룹 revision을 올리면, worker는 실행 시점에 409와 같은 사유로 잡을 종료하고 그 사실을 상태에 남긴다. UI는 검토함을 다시 읽게 안내한다. 오늘 사건에서도 분석 실행과 그룹 승인이 겹쳐 돌았다.
- **lease 시간.** 판정 1회가 250초까지 관측됐다. lease는 생성 잡의 claim timeout을 재사용하되, 그 값이 판정 2회(판정과 repair)보다 길어야 한다. 짧으면 실행 중인 잡을 다른 claim이 가로챈다. 구현 시 값을 확인한다.

## Deferred / out of scope

- **분석 실행(`POST …/analysis/jobs/{job_id}/run`)의 동기 경로.** 같은 날 05:11:43에 이 경로도 **499**를 냈다. 추출(221초)과 정체성 판정 여러 회가 요청 안에서 돌았다. 같은 처방이 필요해 보이지만, 분석 잡은 이미 자체 상태 모델(`analysis_jobs`)이 있어 결정 갈래가 다르다. **별도 브리프로 다룬다.** 이번 슬라이스에서는 건드리지 않는다.
- **judge 응답이 두 번 연속 파싱에 실패한 원인.** 감사 기록에 응답 본문이 남지 않아 오늘 데이터로는 확인할 수 없다. 생각 모델의 출력 상한 소진(v1.8.86과 같은 계열)일 가능성이 있지만 추정이다.
- **LLM 지연·가용성 자체**(모델 체인, `LLAMA_NO_THINKING_MODELS`).
- **그룹 거절·개별 승인.** LLM을 부르지 않아 수 초 안에 끝나므로 동기로 둔다.
- **현재 배포된 동기 경로의 524 임시 UI 처리**(위 c안). 비동기 전환으로 원인이 사라지므로 따로 만들지 않는다.

## SoT 개정 범위 (결정 후)

- 그룹 승인 POST의 응답 계약을 200 동기 결과에서 202 접수로 바꾼다.
- D2-A이면 진행 조회 GET operation을 1개 추가한다(operation 수 +1, OpenAPI 잠금 목록 등재).
- 활동 로그 기록 시점을 잡 완료로 옮긴다(모양은 무변).
- 새 worker 서비스를 배포 구성에 추가한다.
