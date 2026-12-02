"""관리자 표면 route (``/admin/*`` 11 operation, D8-5·D8-6 + 승인제 가입(2026-08-22)).

``main.py`` 의 ``create_app()`` 에서 옮겨온 register 함수(R1). handler 본문은
byte-동일이다. 이 모듈은 **Slice 2(관리자 주소 분리)** 의 재료가 된다 —
``create_admin_app()`` 가 이 ``register_admin`` 만 호출하는 별도 앱을 올리면
product 앱에는 ``/admin`` 라우트가 남지 않는다(A1=ⓑ).

15개 서비스를 명시 인자로 받는다(purge 핸들러가 파괴 그래프 전체를 쓴다).
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import Depends, HTTPException

from services.application.app.auth.users import (
    DuplicateUsername,
    InvalidUserInput,
    LastActiveAdmin,
    SignupNotPending,
    UserNotFound,
)

from ..api.models import (
    AccessGrantCreateRequest,
    AccessGrantCreateResponse,
    AdminAccountReconcileRequest,
    AdminAccountReconcileResult,
    AdminAccountReconcileSurvey,
    AdminAuditEventListResponse,
    AdminObservabilityKpiResponse,
    AdminProjectListResponse,
    AdminQuotaLimitsChangeRequest,
    AdminQuotaPendingPayload,
    AdminQuotaPolicyDetailResponse,
    AdminQuotaPolicyListResponse,
    AdminQuotaPolicyPayload,
    AdminProjectPayload,
    AdminSignupListResponse,
    AdminQuotaSuspendRequest,
    AdminSignupPayload,
    AdminUserListResponse,
    AdminUserPayload,
    CreateUserRequest,
    PurgeProjectRequest,
    QuotaWindowPayload,
)
from ..api.errors import (
    _ERRORS_ADMIN,
    _ERRORS_ADMIN_400_404,
    _ERRORS_ADMIN_400_409,
    _ERRORS_ADMIN_400_404_409,
    _ERRORS_ADMIN_404,
    _ERRORS_ADMIN_404_409,
    _STORAGE_ERRORS,
)
from ..api.dependencies import (
    _REQUIRE_ADMIN,
    require_admin_user,
)
from services.application.app.auth.admin_audit import AdminAuditEvent
from services.application.app.core_sot.service import NotFound
from services.application.app.observability.kpi import aggregate_global_kpi
from services.application.app.quota.policy import QuotaLimits, QuotaStatus


async def execute_project_purge(
    *,
    project_id: str,
    reason: str,
    acting_user_id: str,
    core_sot,
    admin_audit,
    project_name_history,
    memory,
    analysis,
    review_queue,
    identity_groups,
    identity_group_approvals,
    gate_findings,
    writing_generation_jobs,
    writing_scratch,
    writing_loop_audit,
    llm_call_audit,
    access_grants,
    activity,
    sync_outbox,
) -> None:
    """프로젝트 영구 파기의 **한 벌뿐인 본체** (D8-6d, 2026-08-28 소유자 경로 공유).

    admin purge(``POST /admin/projects/{id}/purge``)와 소유자 purge
    (``POST /projects/{id}/purge``, projects 라우터)가 **같은 파괴 그래프**를 쓴다
    — 두 벌이 되면 어느 한쪽만 새 서비스를 받아 조용한 고아를 만든다(D5 부분
    삭제). 권한 차이만 라우터가 정한다.

    D8-6d 원 주석: 영구 파기(불가역). archive(soft)와 달리 24컬렉션(v1.8.11
    `scene_notes` 합류 19 + 2026-09-02 identity group 3 + v1.8.29
    `candidate_identity_group_approvals` + v1.8.82 `scene_drafts`)을 hard delete 하고
    indexing outbox 로 worker 가 vector/index 5백엔드를 파기(6c _drain_purge).
    응답은 204(리소스 소멸). 2단계 삭제는 UI 관례가 아니라 여기서 강제한다:
    active project 는 먼저 archive해야 하며 아니면 409.

    ★ 알려진 한계 — **재시도는 멱등이 아니다**(2026-08-02 정정. v1.7.74 는 이 자리에
    "클라이언트 재시도(멱등)"라고 적었으나 거짓이었다). core_sot 이 **먼저** 지워지므로,
    아래 derived 단계에서 mongo 장애가 나 전역 handler 가 503 을 내면 **수습할 방법이
    없다**: 재시도는 core_sot 이 비어 404 로 끝나고 derived 에 도달하지 못한다. 남는
    derived 는 무해하지 않다 — llm_call_audits 에 프롬프트 본문이, scratch 에 원고
    후보가 남는다(D5 부분 삭제 금지 위반). **수습은 `scripts/purge_reconciler.py`**
    가 한다(projects 에 없는 project_id 의 잔류를 찾아 파기 + PROJECT_PURGED enqueue).
    D4=A(오너 2026-08-02)로 현행 순서+reconciler를 유지한다.
    한계 자체는 AdminProjectPurgeTest 의
    test_a_second_purge_is_404_and_never_reaches_the_derived_services 가 잠근다.
    """
    try:
        project = core_sot.get_project(project_id=project_id)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not project.archived:
        raise HTTPException(
            status_code=409, detail="project must be archived before purge"
        )

    # D3/D5=A. This first write is fail-closed: without it the destructive
    # action does not begin. It intentionally survives the project graph.
    # (``admin_user_id`` 필드에 소유자 purge 의 행위자 id 가 들어간다 — 파기 감사
    # 원장의 행위자 축이지 admin 권한의 증명이 아니다.)
    requested = admin_audit.record_purge_requested(
        admin_user_id=acting_user_id,
        target_project_id=project_id,
        reason=reason,
    )
    try:
        # Slice 8.2c (N3=A, owner 2026-08-05): snapshot the name **before**
        # anything is destroyed. This is the one product value that outlives
        # the purge, so that a usage-ledger row can be read by a human
        # instead of answering with a bare id.
        #
        # Order and failure direction are both load-bearing. Moving this
        # below ``core_sot.purge_project`` would destroy the project first
        # and then, on a storage failure, lose the name forever — the exact
        # state the owner decision reverses. Wrapping it in ``try/except``
        # would do the same silently. It sits inside this block so a failure
        # still records the ``failed`` audit outcome and answers 503.
        project_name_history.record_purged(
            project_id=project_id, name=project.name
        )
        core_sot.purge_project(project_id=project_id)
        memory.purge_project(project_id=project_id)
        analysis.purge_project(project_id=project_id)
        review_queue.purge_project(project_id=project_id)
        # 2026-09-02 Slice 0: identity group 3컬렉션(그룹·멤버·관계)도 project
        # 자식 — 남으면 미승인 후보 그룹·판정이 프로젝트보다 오래 산다.
        identity_groups.purge_project(project_id=project_id)
        # 정체성 그룹 Slice 5(2026-09-04): 승인 진행 문서도 project 자식 —
        # 그룹·멤버·관계와 같은 짝으로 지운다.
        identity_group_approvals.purge_project(project_id=project_id)
        gate_findings.purge_project(project_id=project_id)
        writing_generation_jobs.purge_project(project_id=project_id)
        writing_scratch.purge_project(project_id=project_id)
        writing_loop_audit.purge_project(project_id=project_id)
        llm_call_audit.purge_project(project_id=project_id)
        # D8-5e grants are project children and disappear. The separate
        # admin tombstone above is the explicit minimal D5 exception.
        access_grants.purge_project(project_id=project_id)
        # Phase 9 (I1·I2): 활동 로그는 **프로젝트 자식**이라 여기서 함께 사라진다.
        # 살려 두면 개명 이력·제목·저장 이벤트가 통째로 삭제 예외로 승격돼
        # D8-6 이 무너진다. 빠뜨려도 reconciler 가 `project_id` 로 수습하지만
        # 그것은 안전망이지 계약이 아니다.
        activity.purge_project(project_id=project_id)
        sync_outbox.enqueue_project_purged(project_id=project_id)
    except Exception as exc:
        try:
            admin_audit.record_purge_outcome(
                requested,
                outcome="failed",
                error_kind=(
                    "storage_error"
                    if isinstance(exc, _STORAGE_ERRORS)
                    else "not_found" if isinstance(exc, NotFound)
                    else "internal_error"
                ),
            )
        except Exception:
            # D5=A: outcome is best-effort after the fail-closed requested
            # row. Never replace the actual purge failure with audit noise.
            pass
        if isinstance(exc, NotFound):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise
    try:
        admin_audit.record_purge_outcome(requested, outcome="succeeded")
    except Exception:
        # The irreversible work already completed. Returning 503 here would
        # falsely tell the client to retry an endpoint that cannot retry.
        pass
    return None


def register_admin(
    app,
    *,
    users,
    core_sot,
    quota=None,
    access_grants,
    admin_audit,
    account_reconcile=None,
    llm_call_audit,
    writing_loop_audit,
    memory,
    analysis,
    review_queue,
    identity_groups,
    identity_group_approvals,
    gate_findings,
    writing_generation_jobs,
    writing_scratch,
    sync_outbox,
    project_name_history,
    activity,
) -> None:
    # --- Admin (D8-5, D6=A minimal admin) ---------------------------------
    # Users only: the all-projects list and the global KPI are their own slices,
    # and project *content* stays behind the ownership boundary — an admin
    # reaches another user's project only through the audited, expiring grant
    # the owner chose in F1=C, which is a later slice too.

    def _admin_user_payload(user) -> dict[str, object]:
        return {
            "id": user.id, "username": user.username,
            "is_admin": user.is_admin, "is_active": user.is_active,
            "status": user.status,
            # Slice 4b(2026-09-12): 탈퇴 축의 두 스탬프 — 서버 값 그대로.
            "withdrawal_requested_at": user.withdrawal_requested_at,
            "purge_started_at": user.purge_started_at,
        }

    @app.get("/admin/users", response_model=AdminUserListResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def list_users() -> dict[str, object]:
        return {"users": [_admin_user_payload(u) for u in users.list_users()]}

    # --- Admin quota operations read surface (Phase 8.5-a, D1~D3 of
    # plans/08-5-usage-admin-cms-decisions.md; owner 2026-08-23). Reads only —
    # the change/suspend endpoints and their audit are 8.5-b. Reads are not
    # admin-audited (D3=ⓑ audits changes only; list polling must not flood the
    # audit store).
    def _quota_unavailable() -> HTTPException:
        # Same face as /me/quota: an unassembled enforcement must not read as
        # "unlimited" (Q4=A kin — measurement failure is not free service).
        return HTTPException(
            status_code=503, detail="request quota enforcement is not configured"
        )

    def _pending_payload(policy_row) -> AdminQuotaPendingPayload | None:
        # H2: an expired reservation must never render as "pending" — filter by
        # effective_at against the policy service's own clock.
        if policy_row is None or policy_row.pending is None:
            return None
        if policy_row.pending.effective_at <= quota.policy.now():
            return None
        return AdminQuotaPendingPayload(
            daily_limit=policy_row.pending.limits.daily_limit,
            weekly_limit=policy_row.pending.limits.weekly_limit,
            status=policy_row.pending.limits.status.value,
            effective_at=policy_row.pending.effective_at,
        )

    def _quota_policy_payload(user, snapshot) -> AdminQuotaPolicyPayload:
        policy_row = quota.policy.policy_row(user.id)
        return AdminQuotaPolicyPayload(
            user_id=user.id,
            username=user.username,
            is_active=user.is_active,
            status=snapshot.status.value,
            unlimited=snapshot.daily_limit is None and snapshot.weekly_limit is None,
            remaining=snapshot.daily_remaining
            if snapshot.daily_remaining is not None
            and (snapshot.weekly_remaining is None
                 or snapshot.daily_remaining <= snapshot.weekly_remaining)
            else snapshot.weekly_remaining,
            daily=QuotaWindowPayload(
                limit=snapshot.daily_limit, used=snapshot.daily_used,
                remaining=snapshot.daily_remaining,
                resets_at=snapshot.daily_resets_at),
            weekly=QuotaWindowPayload(
                limit=snapshot.weekly_limit, used=snapshot.weekly_used,
                remaining=snapshot.weekly_remaining,
                resets_at=snapshot.weekly_resets_at),
            has_pending=_pending_payload(policy_row) is not None,
        )

    @app.get("/admin/quota-policies", response_model=AdminQuotaPolicyListResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def list_quota_policies() -> dict[str, object]:
        # 정책 행이 없는 활성 회원도 포함한다(D1 브리프) — 목록에서 조용히 빠지면
        # "무제한인 줄 알았는데 기본 20" 사고가 보이지 않는다. 비활성 회원은
        # 로그인할 수 없으므로 운영 목록에서 제외한다(상세는 볼 수 있다).
        if quota is None:
            raise _quota_unavailable()
        return {"policies": [
            _quota_policy_payload(
                user,
                quota.snapshot(user_id=user.id, member_created_at=user.created_at),
            )
            for user in users.list_users() if user.is_active
        ]}

    def _quota_detail(user) -> dict[str, object]:
        """조회 상세·변경·정지 응답이 같은 모양을 쓴다 — 변경 응답이 발효
        결과(유효 한도·pending)를 즉시 확인시키는 것이 8.5 브리프 §5 다."""
        snapshot = quota.snapshot(
            user_id=user.id, member_created_at=user.created_at)
        base = _quota_policy_payload(user, snapshot)
        policy_row = quota.policy.policy_row(user.id)
        return AdminQuotaPolicyDetailResponse(
            **base.model_dump(),
            stored_daily_limit=None if policy_row is None
            else policy_row.limits.daily_limit,
            stored_weekly_limit=None if policy_row is None
            else policy_row.limits.weekly_limit,
            pending=_pending_payload(policy_row),
            updated_at=None if policy_row is None else policy_row.updated_at,
        ).model_dump()

    @app.get("/admin/quota-policies/{user_id}",
             response_model=AdminQuotaPolicyDetailResponse,
             responses=_ERRORS_ADMIN_404, dependencies=_REQUIRE_ADMIN)
    async def read_quota_policy(user_id: str) -> dict[str, object]:
        # H2 핵심: 이 endpoint 는 stored_limits/pending 을 진단용으로 **갈라**
        # 보여준다. 유효 한도는 부모 필드(effective snapshot)가 유일하다.
        if quota is None:
            raise _quota_unavailable()
        user = users.get_by_id(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="no such user")
        return _quota_detail(user)

    # --- Phase 8.5-b: 한도 변경·정지/해제 + 감사 (D2=ⓐ·D3=ⓑ, 오너 2026-08-23).
    # 감사는 변경 뒤에 남고 호출부가 예외를 삼키지 않는다(fail-closed) —
    # 감사 쓰기 실패가 요청을 죽여야 "기록했지만 사실은 못 했다"가 없다.
    def _audit_quota_change(
        current, *, target_user, change: str, reason: str,
    ) -> None:
        if admin_audit is not None:
            admin_audit.record_member_quota_change(
                admin_user_id=current.id,
                target_user_id=target_user.id,
                change=change,
                reason=reason,
            )

    @app.post("/admin/quota-policies/{user_id}/limits",
              response_model=AdminQuotaPolicyDetailResponse,
              responses=_ERRORS_ADMIN_400_404,
              dependencies=_REQUIRE_ADMIN)
    async def change_quota_limits(
        user_id: str,
        body: AdminQuotaLimitsChangeRequest,
        current=Depends(require_admin_user),
    ) -> dict[str, object]:
        if quota is None:
            raise _quota_unavailable()
        if body.daily_limit is None and body.weekly_limit is None:
            raise HTTPException(
                status_code=400,
                detail="daily_limit or weekly_limit must be specified",
            )
        for value, name in ((body.daily_limit, "daily_limit"),
                            (body.weekly_limit, "weekly_limit")):
            if value is not None and value < 0:
                raise HTTPException(
                    status_code=400, detail=f"{name} must not be negative")
        if not body.reason.strip():
            raise HTTPException(status_code=400, detail="reason is required")
        user = users.get_by_id(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="no such user")
        # ★ suspended 회원의 한도 변경이 정지를 몰래 풀지 않는다 — P6 해석의
        # status 축을 현재값으로 유지해 target 을 만든다(set_limits 는
        # status 미지정 시 ACTIVE 로 해석하므로 명시가 필수다).
        effective = quota.policy.limits_for(user.id)
        before = (effective.daily_limit, effective.weekly_limit)
        quota.policy.set_limits(
            user_id=user.id, created_at=user.created_at,
            target=QuotaLimits(
                daily_limit=body.daily_limit,
                weekly_limit=body.weekly_limit,
                status=effective.status,
            ),
        )
        _audit_quota_change(
            current, target_user=user,
            change=(f"daily {before[0]}->{body.daily_limit}, "
                    f"weekly {before[1]}->{body.weekly_limit}"),
            reason=body.reason,
        )
        return _quota_detail(user)

    def _toggle_status(user_id: str, *, status, change: str, reason: str,
                       current) -> dict[str, object]:
        if quota is None:
            raise _quota_unavailable()
        if not reason.strip():
            raise HTTPException(status_code=400, detail="reason is required")
        user = users.get_by_id(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="no such user")
        quota.policy.set_status(user_id=user.id, status=status)
        _audit_quota_change(current, target_user=user, change=change,
                            reason=reason)
        return _quota_detail(user)

    @app.post("/admin/quota-policies/{user_id}/suspend",
              response_model=AdminQuotaPolicyDetailResponse,
              responses=_ERRORS_ADMIN_400_404,
              dependencies=_REQUIRE_ADMIN)
    async def suspend_quota(
        user_id: str, body: AdminQuotaSuspendRequest,
        current=Depends(require_admin_user),
    ) -> dict[str, object]:
        # 정지는 즉시다(D1ⓒ·D2) — 다음 요청부터 403(Q5=B·P5). 한도·pending 은
        # 그대로: 정지는 한도 축이 아니다.
        # H1(2026-08-23 검증, 오너 결정 — 자기 정지 금지): 마지막 관리자가 자기
        # quota 를 정지하는 셀프 잠금은 서비스 운영 불능이다(F2 의 정신 — 관리자
        # population 이 아니라 운영 연속성의 축). 자기 해제(activate)는 막지
        # 않는다: 관리자 라우트에 enforce_quota 가 없어 정지된 관리자도 여기는
        # 도달한다.
        if user_id == current.id:
            raise HTTPException(
                status_code=400,
                detail="administrators cannot suspend their own quota",
            )
        return _toggle_status(
            user_id, status=QuotaStatus.SUSPENDED, change="suspend",
            reason=body.reason, current=current)

    @app.post("/admin/quota-policies/{user_id}/activate",
              response_model=AdminQuotaPolicyDetailResponse,
              responses=_ERRORS_ADMIN_400_404,
              dependencies=_REQUIRE_ADMIN)
    async def activate_quota(
        user_id: str, body: AdminQuotaSuspendRequest,
        current=Depends(require_admin_user),
    ) -> dict[str, object]:
        # 해제는 quota 상태만 되돌린다 — 계정 비활성화(단방향 D6)와 별개 축.
        return _toggle_status(
            user_id, status=QuotaStatus.ACTIVE, change="activate",
            reason=body.reason, current=current)

    @app.post("/admin/users", response_model=AdminUserPayload,
              responses=_ERRORS_ADMIN_400_409, dependencies=_REQUIRE_ADMIN)
    async def create_user(request: CreateUserRequest) -> dict[str, object]:
        try:
            user = users.create_user(
                # C-6: an administrator is choosing a password for someone else,
                # so it is single-use — the account replaces it at first sign-in.
                must_change_password=True,
                username=request.username,
                password=request.password,
                is_admin=request.is_admin,
            )
        except DuplicateUsername as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidUserInput as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _admin_user_payload(user)

    @app.post("/admin/users/{user_id}/deactivate",
              response_model=AdminUserPayload,
              responses=_ERRORS_ADMIN_404_409, dependencies=_REQUIRE_ADMIN)
    async def deactivate_user(user_id: str) -> dict[str, object]:
        try:
            user = users.deactivate_user(user_id)
        except UserNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LastActiveAdmin as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _admin_user_payload(user)

    # --- Account residual reconcile (Slice 4b, owner 2026-09-12 ①ⓐ·②ⓐ·③ⓐ).
    # A ``purge_started_at`` stamp with the row still present is the daemon-
    # failure state D3=A leaves behind. The destructive body is shared with the
    # script (``deletion/account_reconcile.py`` — one body, never two); this
    # surface adds the survey step and the audit trail, both owner decisions.
    def _reconcile_unavailable() -> HTTPException:
        # Same shape as the quota read: an unassembled destructive tool must
        # not answer 404 ("nothing to do") — it must say it is not configured.
        return HTTPException(
            status_code=503, detail="account reconcile is not configured"
        )

    def _stalled_user_or_error(user_id: str):
        # 대상 계약 한 곳: 없으면 404, 스탬프 없으면(=정리 대상 아님) 409 —
        # 프로젝트 purge 의 "must be archived before purge" 409 와 대칭이다.
        # 호출 시점 재확인이므로 조사와 실행 사이에 유예 만료 청구가 끼어들어도
        # 이 자리에서 걸린다(브리프 후속 고려 "실행 중 경합").
        stored = users.get_by_id(user_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="user does not exist")
        if stored.purge_started_at is None:
            raise HTTPException(
                status_code=409,
                detail="purge has not started for this account",
            )
        return stored

    @app.get("/admin/users/{user_id}/reconcile",
             response_model=AdminAccountReconcileSurvey,
             responses=_ERRORS_ADMIN_404_409, dependencies=_REQUIRE_ADMIN)
    async def survey_account_reconcile(user_id: str) -> dict[str, object]:
        # ②ⓐ: 조사는 dry-run — 잔여 프로젝트·묘비 유무만 보고 파괴가 없다.
        if account_reconcile is None:
            raise _reconcile_unavailable()
        _stalled_user_or_error(user_id)
        survey = account_reconcile.survey(user_id)
        return {
            "leftover_projects": survey.leftover_projects,
            "has_username_tombstone": survey.has_username_tombstone,
        }

    @app.post("/admin/users/{user_id}/reconcile",
              response_model=AdminAccountReconcileResult,
              responses=_ERRORS_ADMIN_400_404_409,
              dependencies=_REQUIRE_ADMIN)
    async def reconcile_account(
        user_id: str, request: AdminAccountReconcileRequest,
        current=Depends(require_admin_user),
    ) -> dict[str, object]:
        # ③ⓐ: 프로젝트 purge 의 2단계 감사 선례 — fail-closed 요청 행 → 실행 →
        # 결과 행. 사유는 감사 행에 그대로 남는다(quota 정지와 같은 400 얼굴).
        if account_reconcile is None:
            raise _reconcile_unavailable()
        _stalled_user_or_error(user_id)
        reason = request.reason.strip()
        if not reason:
            raise HTTPException(status_code=400, detail="reason is required")
        requested = admin_audit.record_account_reconcile_requested(
            admin_user_id=current.id, target_user_id=user_id, reason=reason,
        )
        try:
            result = account_reconcile.reconcile(user_id)
        except Exception as exc:
            try:
                admin_audit.record_purge_outcome(
                    requested,
                    outcome="failed",
                    error_kind=(
                        "storage_error"
                        if isinstance(exc, _STORAGE_ERRORS)
                        else "internal_error"
                    ),
                )
            except Exception:
                # 실패 기록이 실제 실패를 덮지 않는다(execute_project_purge 선례).
                pass
            raise
        try:
            admin_audit.record_purge_outcome(requested, outcome="succeeded")
        except Exception:
            # 실행은 이미 끝났다 — 503 은 재시도 불가한 경로를 재시도하게 한다.
            pass
        return {
            "leftover_projects": result.leftover_projects,
            "swept": result.swept,
            "has_username_tombstone": result.has_username_tombstone,
            "removed_user_row": result.removed_user_row,
        }

    # --- Signup approval (owner 2026-08-22: requests are public, the check is
    # admin). Approve/reject operate on *pending* rows only — the service
    # enforces that, so a resolved account can never change status again (an
    # active account is deactivated, not rejected; that path kills sessions).
    # Like the other account operations these are not admin-audited: the audit
    # collections cover the project-content exceptions (purge, grants), and
    # widening them is a separate decision, not this slice's default.

    @app.get("/admin/signup-requests",
             response_model=AdminSignupListResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def list_signup_requests() -> dict[str, object]:
        return {"requests": [
            {
                "id": user.id,
                "username": user.username,
                "requested_at": user.created_at,
            }
            for user in users.list_pending_signups()
        ]}

    @app.post("/admin/signup-requests/{user_id}/approve",
              response_model=AdminSignupPayload,
              responses=_ERRORS_ADMIN_404_409, dependencies=_REQUIRE_ADMIN)
    async def approve_signup(user_id: str) -> dict[str, object]:
        try:
            user = users.approve_signup(user_id)
        except UserNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SignupNotPending as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "id": user.id, "username": user.username,
            "requested_at": user.created_at,
        }

    @app.post("/admin/signup-requests/{user_id}/reject",
              response_model=AdminSignupPayload,
              responses=_ERRORS_ADMIN_404_409, dependencies=_REQUIRE_ADMIN)
    async def reject_signup(user_id: str) -> dict[str, object]:
        try:
            user = users.reject_signup(user_id)
        except UserNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SignupNotPending as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "id": user.id, "username": user.username,
            "requested_at": user.created_at,
        }

    @app.get("/admin/observability/kpi",
             response_model=AdminObservabilityKpiResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def admin_observability_kpi_endpoint() -> dict[str, object]:
        # D8-5c: the deployment-wide read-out. Pure aggregation, like its
        # per-project sibling — no provider call, no scope. No 404: unlike the
        # project route there is nothing to look up, and no 403 for ownership
        # either, because it reads counts rather than any project's content.
        kpi = aggregate_global_kpi(
            calls=llm_call_audit.list_all_calls(),
            loop_runs=writing_loop_audit.list_all_runs(),
        )
        return {
            "projects_considered": kpi.projects_considered,
            "totals": asdict(kpi.totals),
            "sites": [asdict(site) for site in kpi.sites],
            "gate": asdict(kpi.gate),
            "loop": asdict(kpi.loop),
        }

    def _admin_audit_payload(event: AdminAuditEvent) -> dict[str, object]:
        return {
            "id": event.id,
            "operation_id": event.operation_id,
            "admin_user_id": event.admin_user_id,
            "action": event.action,
            "target_type": event.target_type,
            "target_project_id": event.target_project_id,
            "reason": event.reason,
            "outcome": event.outcome,
            "at": event.at,
            "error_kind": event.error_kind,
        }

    @app.get("/admin/audit-events", response_model=AdminAuditEventListResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def list_admin_audit_events() -> dict[str, object]:
        # Slice 4b: 파괴 이벤트 축(purge·account_reconcile) — 회원 정책
        # (member_quota_policy)은 파괴가 아니므로 계속 이 화면 밖이다.
        return {"events": [
            _admin_audit_payload(event)
            for event in admin_audit.list_destructive_events()
        ]}

    @app.get("/admin/projects", response_model=AdminProjectListResponse,
             responses=_ERRORS_ADMIN, dependencies=_REQUIRE_ADMIN)
    async def list_all_projects() -> dict[str, object]:
        # D8-5b (F1=C): every project, whoever owns it — id·name·archived·owner.
        # **Metadata only.** This is the one admin surface that names projects it
        # does not own, so the boundary matters: it lists *that* they exist and
        # who owns them, and nothing from inside them. Reading a project's
        # contents still requires the audited, expiring grant of D8-5e.
        #
        # `owner_id` is returned raw rather than resolved to a username: the
        # admin console already lists users (`GET /admin/users`), so joining here
        # would add an N+1 to serve a name the caller can already map.
        #
        # Archived projects are included — an administrator asking "what exists"
        # wants the archived ones too (they are soft-deleted, not gone), and the
        # flag lets the caller decide.
        return {"projects": [
            {
                "id": p.id, "name": p.name, "archived": p.archived,
                "owner_id": p.owner_id,
            }
            for p in core_sot.list_projects()
        ]}

    @app.post("/admin/projects/{project_id}/access-grants",
              response_model=AccessGrantCreateResponse, status_code=201,
              responses=_ERRORS_ADMIN_404, dependencies=_REQUIRE_ADMIN)
    async def issue_access_grant(
        project_id: str, request: AccessGrantCreateRequest,
        current=Depends(require_admin_user),
    ) -> dict[str, object]:
        # D8-5e (F1=C, owner 2026-08-02). Ownership refuses administrators too;
        # this is the audited, expiring way past it. It sits in the ADMIN tier
        # for the same reason purge does — the path names a project but the
        # check is "are you an administrator", not "do you own this".
        #
        # 404 before issuing: a grant to a project that does not exist would be
        # an audit record about nothing, and it would let an administrator probe
        # for project ids through a 201.
        try:
            core_sot.get_project(project_id=project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        grant = access_grants.issue(
            admin_user_id=current.id,
            project_id=project_id,
            reason=request.reason,
        )
        return {"grant": {
            "id": grant.id,
            "project_id": grant.project_id,
            "admin_user_id": grant.admin_user_id,
            "reason": grant.reason,
            "created_at": grant.created_at,
            "expires_at": grant.expires_at,
        }}

    @app.post("/admin/projects/{project_id}/purge", status_code=204,
              response_model=None, responses=_ERRORS_ADMIN_404_409,
              dependencies=_REQUIRE_ADMIN)
    async def purge_project(
        project_id: str, request: PurgeProjectRequest,
        current=Depends(require_admin_user),
    ) -> None:
        # D8-6d: 영구 파기(불가역). 파괴 그래프 전체는 register_admin 밖의 공유
        # 함수 ``execute_project_purge`` 다 — 소유자 purge(2026-08-28)가 **같은
        # 그래프**를 쓴다. 두 벌이 되면 어느 한쪽만 새 서비스를 받아 조용한 고아를
        # 만든다(D5 부분 삭제).
        await execute_project_purge(
            project_id=project_id, reason=request.reason,
            acting_user_id=current.id,
            core_sot=core_sot, admin_audit=admin_audit,
            project_name_history=project_name_history,
            memory=memory, analysis=analysis, review_queue=review_queue,
            identity_groups=identity_groups,
            identity_group_approvals=identity_group_approvals,
            gate_findings=gate_findings,
            writing_generation_jobs=writing_generation_jobs,
            writing_scratch=writing_scratch,
            writing_loop_audit=writing_loop_audit,
            llm_call_audit=llm_call_audit, access_grants=access_grants,
            activity=activity, sync_outbox=sync_outbox,
        )

    @app.post("/admin/projects/{project_id}/archive",
              response_model=AdminProjectPayload,
              responses=_ERRORS_ADMIN_404,
              dependencies=_REQUIRE_ADMIN)
    async def admin_archive_project(
        project_id: str, current=Depends(require_admin_user),
    ) -> dict[str, object]:
        # 관리 콘솔의 purge 진입점 보강(2026-08-28 오너 결정) — purge 는 archived
        # 프로젝트만 받는데 그 상태로 만드는 화면 경로가 없어 도달이 막혀 있었다.
        # 소유자의 DELETE /projects/{id} 와 같은 시퀀스를 admin 권한으로만.
        # 활동 행은 남기지 않는다(I3): 관리자 행위는 활동 로그가 아닌 관리자 축의
        # 것이다 — 소유자는 상태(보관됨)로 이 변화를 본다.
        try:
            project = core_sot.archive_project(project_id=project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        sync_outbox.enqueue_project_archived(project_id=project_id)
        return {
            "id": project.id, "name": project.name,
            "archived": project.archived, "owner_id": project.owner_id,
        }
