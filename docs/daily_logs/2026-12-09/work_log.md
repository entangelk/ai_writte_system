# 2026-12-09 작업 로그

## Goals

- 현재 애플리케이션 및 배포 환경의 암호체계를 전수 확인한다.
- 양자내성 암호(PQC) 전환 범위를 오너와 확정한 뒤 적용 및 회귀 검증을 마친다.

## Completed work

- **암호체계 전수 점검**:
  - 애플리케이션 코드 내 비대칭 암호(RSA·ECDSA·Ed25519·ECDH) 사용은 0건이며, 인증은 서버측 세션 + HttpOnly 쿠키(D2=A), 비밀번호는 `Argon2id`(`argon2-cffi`)로 구성돼 있음을 확인했다.
  - 배포 호스트 실측 결과, 전송 구간(TLS)은 인바운드(Cloudflare 엣지 + `cloudflared` QUIC 터널 1순위 `X25519MLKEM768`)와 아웃바운드(컨테이너 `OpenSSL 3.5.x`, 외부 API 실제 핸드셰이크 `TLSv1.3` / `X25519MLKEM768` / `TLS_AES_256_GCM_SHA384`) 모두 이미 PQC 하이브리드 키 교환이 활성화돼 있음을 확인했다.
- **세션 토큰 엔트로피·해시 강도 상향 (체크포인트 `b22d71dc`)**:
  - [sessions.py](../../../services/application/app/auth/sessions.py): 기본 세션 토큰 길이를 `32 bytes`(256-bit)에서 `DEFAULT_SESSION_TOKEN_BYTES = 64`(512-bit, base64url 86자)로 확장하고, 서버 저장 해시 `hash_token()`을 `SHA-256`에서 `SHA3-512`(128 hex chars, Grover 기준 256-bit 양자 안전 마진)로 전환했다.
  - 기존 7일 TTL(`DEFAULT_SESSION_TTL = timedelta(days=7)`) 세션이 배포 직후 끊기지 않도록 `hash_token_legacy_sha256()`를 두고 `resolve()`와 `revoke()`에서 `SHA3-512` 미스 시 레거시 `SHA-256` 폴백 조회·삭제를 수행하도록 했다. 신규 세션 생성(`create_session`)은 항상 `SHA3-512`만 기록한다.
  - [test_auth_sessions.py](../../../tests/test_auth_sessions.py): 토큰 엔트로피 하한(86자), `SHA3-512` 해시 강도 가드(`SessionTokenHashStrengthTest`), 7일 레거시 `SHA-256` 세션 롤오버 양방향 가드(`LegacySha256SessionRolloverTest`)를 추가했다.

## Issues found

- 별도 결함 없음. 저장소 `frontend/nginx.conf`와 배포 앞단 `global-nginx`는 모두 HTTP(`listen 80`) 전용이고 실제 TLS 종단이 앞단 터널(`cloudflared`)에 있음을 실측으로 확인해 불필요한 nginx TLS 중복 구성을 피했다.

## Decisions

- **오너 결정(2026-12-09)**:
  - **전송 구간 PQC(①)**: 인바운드·아웃바운드 전 구간이 이미 `X25519MLKEM768`로 동작 중임을 실측 확인해 현행 구성을 유지한다(`cloudflared` strict `--post-quantum` 폴백 금지는 가용성 트레이드오프로 미강제).
  - **저장 데이터 At-Rest 봉투 암호화(②) 및 감사 로그 ML-DSA 서명(④)**: 1인 운영 단계에서 마스터키 분실 시 원고 영구 유실 리스크와 ES·Chroma 평문 색인 구조를 고려해 보류한다.
  - **세션 토큰·해시 강도 상향(③)**: `512-bit` 토큰 + `SHA3-512` 해시로 상향하되, 기존 `SHA-256` 세션은 7일 만료 전까지 무중단 호환(`resolve`/`revoke` 폴백)을 유지한다. `core_sot`의 `content_hash`(SHA-256)는 비비밀 무결성 지문이며 기존 DB 호환 계약이므로 변경하지 않는다.

## Verification

- 인증·정책 계약 전체 집중 회귀(`tests/test_auth*.py`, `tests/test_service_policy_contract.py`): **320 passed / 1438 subtests passed** (0 skipped).
- 포커스 + 타입 검사(`test_auth_sessions.py`, `test_auth_sessions_mongo.py`, `test_auth_api.py`, `test_typecheck.py`): **186 passed / 1362 subtests passed**.
- 문서·저장소 위생 가드(`test_docs_indexes.py`, `test_repo_hygiene.py`): 통과 확인.
- 체크포인트 `b22d71dc` 기준 4종 뮤테이션 검증(모두 원복 후 `git status --short` clean 확인):

| ID | 변이 | 위치 | 실패한 테스트 |
|---|---|---|---|
| M1 | `DEFAULT_SESSION_TOKEN_BYTES = 64` → `32` | [sessions.py](../../../services/application/app/auth/sessions.py#L22) | `DefaultTokenEntropyTest::test_default_tokens_are_unique_and_full_length` |
| M2 | `hash_token`의 `sha3_512` → `sha256` | [sessions.py](../../../services/application/app/auth/sessions.py#L29) | `SessionTokenHashStrengthTest::test_hash_token_uses_sha3_512_not_sha256`, `LegacySha256SessionRolloverTest::test_create_session_writes_only_sha3_512_never_legacy_sha256` |
| M3 | `resolve()`의 레거시 `SHA-256` 폴백 제거 | [sessions.py](../../../services/application/app/auth/sessions.py#L92-L93) | `LegacySha256SessionRolloverTest::test_resolve_accepts_live_legacy_sha256_and_rejects_expired_two_directional` |
| M4 | `revoke()`의 레거시 `SHA-256` 삭제 제거 | [sessions.py](../../../services/application/app/auth/sessions.py#L103) | `LegacySha256SessionRolloverTest::test_revoke_deletes_legacy_sha256_session_without_touching_others` |

## Next steps

- 배포 반영 시 `application`·`admin` 이미지 재빌드 후 재기동(기존 `SHA-256` 세션은 7일 만료 전까지 자동 호환되며, 7일 경과 후 `hash_token_legacy_sha256` 폴백은 원하면 제거 가능).
- `test-mongo` 기동 환경에서 전체 백엔드 전수(`python3 -m pytest -q`)를 실행할 때 본 슬라이스의 신규 테스트(+6 passed) 반영분을 함께 계측한다.

## Argon2id 파라미터 명시 고정 및 로그인 자동 재해시 보강 (`e61a6c4b`, `4a6bb45a`)

- **오너 결정**: 향후 구글 OAuth + 개인 이메일 인증 확장을 감안해 `pyca/cryptography`(`ML-KEM-768`·`ML-DSA-65`)의 선제 도입은 보류하고, 일반 회원 증가 전에 `Argon2id` 파라미터 명시 고정과 로그인 시 자동 재해시 경로를 먼저 보강하기로 했다.
- **구현**:
  - [password.py](../../../services/application/app/auth/password.py): `ARGON2_TIME_COST = 3`, `ARGON2_MEMORY_COST_KIB = 65536`(64 MiB), `ARGON2_PARALLELISM = 4`, `ARGON2_HASH_LEN = 32`, `ARGON2_SALT_LEN = 16`을 명시 고정하고 `needs_rehash()`(`check_needs_rehash`)를 추가했다.
  - [users.py](../../../services/application/app/auth/users.py): `authenticate()` 성공 시 `user.status == USER_STATUS_ACTIVE and not user.must_change_password`인 정상 활성 계정에 한해 `needs_rehash()`가 참이면 `set_password()`로 원자적 재해시하도록 배선했다(1회용 강제 변경 계정의 `must_change_password=True` 보호).
  - [test_auth_password.py](../../../tests/test_auth_password.py): 리터럴 파라미터 문자열(`$argon2id$v=19$m=65536,t=3,p=4$`) 핀, `needs_rehash` 양방향 가드, `authenticate` 자동 재해시 및 `must_change_password` 보존 가드(`AuthenticateAutoRehashTest`)를 추가했다.
- **검증**:
  - `tests/test_auth_password.py`, `tests/test_auth_users.py`, `tests/test_typecheck.py`: **85 passed / 3 subtests passed**.
  - 3종 뮤테이션 검증(초기 M5에서 모듈 상수를 import해 단정한 동어반복 결함을 발견 → 리터럴 핀 `4a6bb45a`으로 교정 후 재실패 확인, 모두 원복 후 `git diff --stat` clean):

| ID | 변이 | 위치 | 실패한 테스트 |
|---|---|---|---|
| M5 | `ARGON2_TIME_COST = 3` → `1` | [password.py](../../../services/application/app/auth/password.py#L20) | `Argon2PasswordHasherTest::test_hash_is_not_plaintext_and_is_argon2id` |
| M6 | `needs_rehash`가 항상 `False` 반환 | [password.py](../../../services/application/app/auth/password.py#L62) | `Argon2PasswordHasherTest::test_needs_rehash_two_directional` |
| M7 | `authenticate()`의 `and not user.must_change_password` 제거 | [users.py](../../../services/application/app/auth/users.py#L620) | `AuthenticateAutoRehashTest::test_authenticate_rehashes_weaker_active_user_without_breaking_forced_change` |

## 미수리 표 즉시 수선 묶음 (`4d46b5e3`)

- **구현**:
  - [analysis.py](../../../services/application/app/routers/analysis.py): `POST /projects/{project_id}/analysis/candidates/{candidate_id}/promote`에 `PUT /memory/{id}`와 동일한 보관 프로젝트 `409` 가드(`if project.archived: raise HTTPException(status_code=409, detail="project is archived")`)를 추가하고 OpenAPI 응답 선언을 `_ERRORS_404_409`로 갱신했다.
  - [schema.d.ts](../../../frontend/src/api/schema.d.ts) · [test_application_api.py](../../../tests/test_application_api.py): OpenAPI 타입을 재생성하고 에러 계약 핀에 `"409"`를 반영했다.
  - [test_memory_api.py](../../../tests/test_memory_api.py): 보관 프로젝트 승격 409 거부 + 활성 프로젝트 승격 200 허용 양방향 회귀 테스트(`test_promote_archived_project_returns_409_and_active_succeeds_two_directional`)를 추가했다.
  - [App.test.tsx](../../../frontend/src/App.test.tsx): 미수리 표에 등재돼 있던 `keeps the scene-notes screen behind the session gate` 플레이크의 fetch 호출 시퀀스 단정을 `await waitFor(...)`로 감쌌다.
- **검증**:
  - 백엔드 집중 회귀(`test_memory_api.py`, `test_memory_manual_edit.py`, `test_application_api.py -k "promote or archived or error_contract"`): **27 passed**.
  - 프런트엔드(`npm run gen:api && npx tsc --noEmit && npm run build && npx vitest run src/App.test.tsx`): 빌드 통과, `App.test.tsx` **34 passed**.
  - 체크포인트 `4d46b5e3` 기준 2종 양방향 뮤테이션 검증(원복 후 `git diff --stat` clean):

| ID | 변이 | 위치 | 실패한 테스트 |
|---|---|---|---|
| M8 | `if project.archived:` → `if False:` | [analysis.py](../../../services/application/app/routers/analysis.py#L310) | `ManualPromotionApiTest::test_promote_archived_project_returns_409_and_active_succeeds_two_directional` |
| M9 | `if project.archived:` → `if True:` | [analysis.py](../../../services/application/app/routers/analysis.py#L310) | `ManualPromotionApiTest::test_promote_archived_project_returns_409_and_active_succeeds_two_directional` |

## 인계

- **커밋 현황**:
  - `origin/main` 반영(`fa00cb9f` 포함): 세션 `512-bit + SHA3-512`(`b22d71dc`), `Argon2id` 파라미터 고정·자동 재해시(`e61a6c4b`, `4a6bb45a`), 작업 로그(`2847b06b`, `64d8999f`).
  - 로컬 `main` 미푸시: `4d46b5e3`(보관 프로젝트 `promote` 409 가드 + `schema.d.ts` + `App.test.tsx` `waitFor`), `4d869d0a` 및 본 인계 문서 정리 커밋. 푸시는 오너가 진행한다.
- **다음 작업자 시작점**:
  1. 미수리 표 잔여 수선 후보: `GenerationPad.tsx`의 `retryable=False` 오류 시 "다시 시도" 버튼 정리, `/writing/generate` TIMEOUT `502→504` 통일([writing.py:469](../../../services/application/app/routers/writing.py#L469)), 응답 시각 4종 `naive datetime` 정규화.
  2. `test-mongo` 기동 환경에서 전체 백엔드 전수(`python3 -m pytest -q`) 실행 시 오늘 추가된 테스트(+7 passed) 반영 기준선 갱신.
  3. 로그인·작업장 스타일 리디자인 실기기 육안 피드백 반영 또는 실연재 코퍼스 후속 관찰.
  4. 회원가입 확장(구글 OAuth + 개인 이메일 인증)은 현재 1인 사용 단계로 오너가 보류(추후 요청 시 결정 브리프부터 착수).

## 동일 본문 최종 저장 시 분석 재실행 조사

- **목표** — 기존 분석을 마친 본문을 수정 없이 최종 저장할 때 실제 분석이 실행되고 사용량이 차감되는지 확인한다.
- **확인 결과** — 배포에서 10:46:52 KST에 접수된 최종 저장은 v4와 본문 및 해시가 같은 v5를 발행했다. v4에는 성공 분석이 있었고, v5의 새 잡이 추출 AI를 1회 호출해 10:47:37에 성공했다. 같은 실행의 `draft_finalize` 사용량 기록 1건을 확인했다.
- **원인** — [최종 저장 서비스](../../../services/application/app/core_sot/service.py#L1280)는 첫 최종 저장에 새 저장 키를 사용한다. [라우터](../../../services/application/app/routers/drafts.py#L789)는 새 snapshot ID로 기본 분석 잡을 찾아 이전 성공 결과를 재사용하지 않는다. [최종 저장 계약](../../plans/final-save-analysis-decisions.md#확정-계약)에 명시된 버전 발행 및 분석 방식과 일치한다.
- **범위와 후속** — 배포 서버의 분석 잡·호출 감사·사용량 원장을 읽기 전용으로 확인하고 운영 동작을 인계 문서에 기록했다. 동일 본문 재사용을 적용할 경우 최종 저장의 버전 발행과 분석 결과 연결 방식을 계약에서 함께 다룬다.

### 후속 결정 및 편집 동작 확인

- **오너 결정** — 최종 저장 요청의 본문이 최신 저장본과 같으면 그 버전을 확정하고, 성공한 분석이 있으면 재사용한다. 성공 분석이 없는 경우의 확정 시점과 분석 실패 처리는 기존 저장 우선 계약과 대조해 구현 전 확인한다.
- **편집 보존** — 현재 일반 저장은 확정 뒤에도 가능하다. 이력에서 중간 버전이나 확정 버전을 열어 고치고 저장하면 새 최신 버전이 추가되며, 기존 버전과 확정 표식은 보존된다. 최신 버전이 확정본과 다르면 `최종 저장 후 수정됨`으로 표시된다.

### 분석 성공 후 최종 확정 적용

- **오너 결정** — 최신 저장본과 본문이 같으면 기존 버전을 선택한다. 성공한 분석 결과가 있으면 즉시 확정하고, 분석이 필요한 경우 본문을 먼저 보존한 뒤 성공 시 확정한다. 분석 실패 시 확정은 보류한다.
- **변경** — Core SOT가 확정 대상을 저장하고 분석 워커가 성공 시 일치하는 대상을 확정한다. 이미 진행 중인 분석은 재사용한다. 편집기는 확정 대기, 성공, 재시도 상태를 구분한다.
- **보존** — 확정 후 저장하거나 중간 버전에서 다시 편집해도 새 버전을 추가한다. 일반 저장은 대기 중인 확정 요청의 대상을 바꾸지 않는다. 요청·응답 구조와 분석 차감 조건은 유지한다.
- **검증** — 프런트 전체 568개 및 빌드 통과. OpenAPI를 재생성한 결과 TypeScript 계약 파일은 동일했다. 테스트 MongoDB를 포함한 백엔드 관련 묶음은 342개와 하위 검사 1,380개가 통과했고, 계약 버전을 대조하는 검사 1개가 잡은 README의 표기를 정본과 일치시켰다. 백엔드 전수는 300초 제한에 도달했다.
- **후속** — 배포 때 API, 분석 워커, 프런트를 함께 갱신한다.

| 적용한 변이 | 위치 | 실패한 테스트 |
|---|---|---|
| 동일 본문 비교를 `False`로 바꿔 항상 새 버전을 저장 | [Core SOT](../../../services/application/app/core_sot/service.py#L1324) | `test_finalizing_identical_text_reuses_latest_version_and_successful_job` |
| 동일 본문 비교를 `True`로 바꿔 변경 본문도 이전 버전을 재사용 | [Core SOT](../../../services/application/app/core_sot/service.py#L1324) | `test_changed_body_gets_new_analysis_even_when_latest_save_is_already_analyzed` |
| 분석이 끝나기 전에 확정 기록을 호출 | [최종 저장 API](../../../services/application/app/routers/drafts.py#L777) | `test_s1_s2_finalize_saves_now_and_analyses_in_the_worker` |

## 전체 회귀 및 집필 검사 골든셋 재실행

- **목표** — `b114fd5c`에서 백엔드·프런트 전체 회귀와 집필 검사 API 골든셋을 다시 실행한다.
- **백엔드** — 같은 커밋의 임시 작업 트리에서 테스트 MongoDB를 연결해 `python3 -m pytest -q`를 실행했다. 3,356개 통과, 2개 실패, 1개 건너뜀, 하위 검사 5,340개 통과.
- **실패 분류** — [정체성 판정 감사 회귀](../../../tests/test_identity_judge_runner_wiring.py#L698)에서 복구 성공 때도 최초 행을 `success`로, 복구 실패 때도 최초 행을 `success`로 기대한다. 최초 파싱 실패를 `parse_error`로 기록하는 `419b242c` 직전에는 두 테스트가 통과했고, 최종 확정 작업 직전인 `18bfa9f8`에서도 이번과 동일하게 실패했다.
- **프런트** — 빌드 통과, Vitest 전체 46개 파일에서 568개 통과.
- **골든셋 방법** — 가상 원고 10건과 [금지·시점·근거 부족 대조군 3건](../../../services/application/app/writing/gate_quality.py)을 각 3회 평가했다. 격리 앱에서 로그인하여 `/writing/gate`를 호출하고 8,192 입력 토큰 예산과 `writing_gate_v5`를 사용했다. 근거 부족 사례의 초기 400 응답은 원고 위치가 빠진 실행 요청에서 나왔다. 위치를 넣어 세 번 다시 실행한 모델 결과를 집계했다. [가상 원고](../../../tests/fixtures/writing_gate_api_goldens.json)

| 골든셋 항목 | 결과 |
|---|---:|
| 기대 판정과 근거 일치 | 38/39 |
| 정상 원고 `pass` | 15/15 |
| 연속성 위반 `revise`와 지정 근거 일치 | 14/15 |
| 연속성 위반 과차단 | 0/15 |
| 명시적 금지·시점 위반 `block` | 6/6 |
| 근거 부족 `retrieve_more` | 3/3 |

- **골든셋 관측** — HTTP 200 응답 38회는 모두 기대와 일치했다. 회상 위반 첫 시도의 모델 출력 검증 실패가 HTTP 502로 기록됐고 같은 사례의 다음 두 시도는 일치했다. 성공 응답의 실제 모델은 `gemma-4-31b-it` 37회와 `gemini-3.5-flash-lite` 1회였다.
- **후속** — 정체성 판정 감사 테스트 두 개의 기대값과 복구 단계별 행의 검증을 맞출 작업이 남았다. 이번 요청은 검증과 기록으로 진행했다.
