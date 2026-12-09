"""분석 도메인 route (``/projects/{project_id}/analysis*`` 26 operation).

``main.py`` 의 ``create_app()`` 에서 옮겨온 register 함수(R1). handler 본문은
byte-동일이다.

**유료 3경로** 가 섞여 있다 — ``run`` · ``compare`` · (정체성 그룹 Slice 5)
``groups/{group_id}/approve`` 가 ``_REQUIRE_PROJECT_OWNER_BILLABLE`` (소유권 →
시행 순서) 이고 나머지 23경로는 ``_REQUIRE_PROJECT_OWNER`` 다. ``run`` 과 ``approve``
는 2026-12-04 부터 202 로 접수만 하고 차감은 워커가 한다(진행 조회 GET 둘은 무료). 그 순서가 곧 "404·403 은 무과금" 이며
``BillableRouteWiringTest`` 가 route 선언에서 직접 잰다(요청 구동 테스트로는
안 보이는 자리다).

``_analysis_job_payload`` 만 ``..api.payloads`` 에서 온다(writing 의 accept 와
공유 — 라우터 분해 3차에서 내림). 나머지 직렬화기 13종·헬퍼 1종
(``_transition_gate_finding``) 은 이 도메인 전용이라 여기 있다.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from services.application.app.analysis.apply import MemoryApplyError, MissingMatchedMemory
from services.application.app.retry_policy import (
    RetryCooldownActive,
)
from services.application.app.analysis.compare import (
    ActionProposal,
    CompareAction,
    CompareJudgeNotConfigured,
    InvalidJudgeResult,
)
from services.application.app.analysis.identity_group_review import (
    GroupNameCorrectionConflict, GroupNameCorrectionInvalid,
)
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupNotFoundError,
    CandidateIdentityGroupRevisionMismatch,
)
from services.application.app.analysis.models import (
    AnalysisCandidateStatus,
    AnalysisJobStatus,
    AnalysisRunStatus,
)
from services.application.app.analysis.reconciliation import ReconciliationAction
from services.application.app.analysis.review_inbox import (
    REVIEW_INBOX_PAGE_DEFAULT,
    REVIEW_INBOX_PAGE_MAX,
    ReviewInboxNotFound,
    candidate_affordances,
    conflict_affordances,
    gate_finding_affordances,
)
from services.application.app.analysis.service import (
    AnalysisNotFound,
    InvalidAnalysisCandidate,
    InvalidCandidateStateTransition,
    InvalidJobStateTransition,
)
from services.application.app.context_search.gate_findings import (
    GateFindingNotFound,
    GateFindingStatus,
    InvalidGateFindingTransition,
)
from services.application.app.context_search.models import AnalysisContextRequest, ContextNeed
from services.application.app.context_search.prior_memory import evaluate_analysis_context_gate
from services.application.app.core_sot.service import NotFound
from services.application.app.memory.models import PromotionMode
from services.application.app.memory.service import (
    MemoryError,
    MemoryNotFound,
    MemoryReindexEnqueueFailed,
)
from services.application.app.observability.llm_call_scope import llm_call_scope
from services.llm_gateway.app.errors import ProviderError

from ..api.dependencies import (
    _REQUIRE_PROJECT_OWNER,
    _REQUIRE_PROJECT_OWNER_BILLABLE,
    analysis_run_charge,
    project_existence_check,
    require_authenticated_user,
    require_quota_standing,
)
from ..api.errors import (
    _BILLABLE_404_CONFIG,
    _BILLABLE_404_409_JUDGE,
    _ERRORS_JOB_RETRY,
    _BILLABLE_404_502_CONFIG,
    _ERRORS_400_404,
    _ERRORS_400_404_409,
    _ERRORS_404,
    _ERRORS_404_409,
    _ERRORS_404_409_JUDGE,
    _ERRORS_404_STORAGE,
    _STORAGE_ERRORS,
    _owned,
    _provider_error_status,
)
from ..api.models import (
    ApplyMemoryRequest,
    ApproveGroupRequest,
    CorrectGroupNameRequest,
    CreateAnalysisJobRequest,
    EditCandidateRequest,
    ReconcileCharacterRequest,
    TagHomonymRequest,
)
from ..api.payloads import _analysis_job_payload, _memory_payload, _scope_payload


def register_analysis(
    app,
    *,
    core_sot,
    analysis,
    memory,
    runner,
    analysis_context,
    compare,
    apply_service,
    review_queue,
    character_reconciliation,
    review_inbox,
    gate_findings,
    llm_call_audit,
    candidate_review,
    identity_group_review,
    activity,
) -> None:
    def _analysis_candidate_payload(candidate) -> dict[str, object]:
        return {
            "id": candidate.id,
            "project_id": candidate.project_id,
            "job_id": candidate.job_id,
            "task_id": candidate.task_id,
            "candidate_type": str(candidate.candidate_type),
            "action": str(candidate.action),
            "status": str(candidate.status),
            "provenance": str(candidate.provenance),
            "confidence": candidate.confidence,
            "source_ref_ids": list(candidate.source_ref_ids),
            "payload": dict(candidate.payload),
        }

    _require_project_exists = project_existence_check(core_sot)

    @app.post("/projects/{project_id}/analysis/jobs", responses=_owned(_ERRORS_404),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def create_analysis_job(
        project_id: str, request: CreateAnalysisJobRequest
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            result = analysis.create_job(
                project_id=project_id,
                snapshot_id=request.snapshot_id,
                idempotency_key=request.idempotency_key,
            )
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "job": _analysis_job_payload(result.job),
            "idempotent_replay": result.idempotent_replay,
        }

    @app.get("/projects/{project_id}/analysis/jobs/{job_id}",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def get_analysis_job(project_id: str, job_id: str) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            job = analysis.get_job(project_id=project_id, job_id=job_id)
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _analysis_job_payload(job)

    @app.get("/projects/{project_id}/analysis/jobs/{job_id}/candidates",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def list_analysis_candidates(
        project_id: str, job_id: str
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            candidates = analysis.list_candidates(project_id=project_id, job_id=job_id)
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "candidates": [
                _analysis_candidate_payload(candidate) for candidate in candidates
            ]
        }

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/retry",
              responses=_owned(_ERRORS_JOB_RETRY),
              dependencies=[
                  *_REQUIRE_PROJECT_OWNER,
                  Depends(require_quota_standing),
              ])
    async def retry_analysis_job(project_id: str, job_id: str) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            job = analysis.retry_failed_job(project_id=project_id, job_id=job_id)
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidJobStateTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RetryCooldownActive as exc:
            raise HTTPException(
                status_code=429, detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
        return _analysis_job_payload(job)

    def _analysis_run_state(project_id: str, job_id: str) -> dict[str, object]:
        """분석 실행의 조회면(2026-12-04 브리프 D4=A) — POST 와 GET 이 같은 모양이다.

        ``status`` 는 실행 요청의 큐 상태다(``queued|running|done``). ``done`` 은
        정체성 판정까지 끝난 뒤다(D2=A). 실행 요청이 없는 옛 잡은 잡이 끝났으면
        ``done``, 아니면 ``null``(접수된 적 없음)이다. 끝난 요청이 남아 있어도 그
        뒤 재시도로 잡이 ``pending`` 이 됐으면 새 접수 전이므로 ``null`` 이다.
        """
        job = analysis.get_job(project_id=project_id, job_id=job_id)
        run = analysis.get_run(project_id=project_id, job_id=job_id)
        terminal = job.status in (
            AnalysisJobStatus.SUCCEEDED, AnalysisJobStatus.FAILED)
        if run is not None and (run.status is not AnalysisRunStatus.DONE
                                or run.error is not None or terminal):
            status: str | None = str(run.status)
        elif terminal:
            status = "done"
        else:
            status = None
        shown = run if status is not None and run is not None else None
        done = status == str(AnalysisRunStatus.DONE)
        return {
            "job_id": job_id,
            "status": status,
            "error": None if shown is None else shown.error,
            "error_detail": None if shown is None else shown.error_detail,
            "job": _analysis_job_payload(job),
            "candidate_count": (
                len(analysis.list_candidates(
                    project_id=project_id, job_id=job_id))
                if done and job.status is AnalysisJobStatus.SUCCEEDED else None
            ),
            "queued_at": None if shown is None else shown.queued_at,
            "finished_at": None if shown is None else shown.finished_at,
        }

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/run",
              status_code=202,
              responses=_owned(_BILLABLE_404_CONFIG),
              dependencies=_REQUIRE_PROJECT_OWNER_BILLABLE)
    async def run_analysis_job(
        project_id: str, job_id: str, http_request: Request,
    ) -> dict[str, object]:
        # 분석 실행을 **비동기로 접수**한다(2026-12-04 브리프 D1~D6=A). 추출과
        # 정체성 판정이 프록시 100초 상한을 넘겨 524 를 냈기 때문이다. LLM 없이
        # 판정되는 거부(404·runner 미구성 503·과금 허용)는 접수 전에 응답하고,
        # 실행·감사 scope·과금은 워커(AnalysisRunJobRunner)가 맡는다. 202 는 요청
        # 경로에서 과금되지 않는다(Q1-b=A) — 입장 영수증을 차감 의도로 들고 간다.
        #
        # 이미 끝난 잡은 재실행하지 않고 현재 상태를 돌려준다(종전 replay 그대로).
        # ``running`` 인데 활성 요청이 없는 잡(워커 밖에서 멈춘 잡)은 접수해 워커가
        # ``interrupted`` 로 닫게 한다 — 그 상태에서 빠져나갈 길이 여기뿐이다(D3=A).
        try:
            _require_project_exists(project_id)
            job = analysis.get_job(project_id=project_id, job_id=job_id)
            if job.status is AnalysisJobStatus.PENDING and runner is None:
                raise HTTPException(
                    status_code=503,
                    detail="analysis runner is not configured",
                )
            if job.status in (AnalysisJobStatus.PENDING,
                              AnalysisJobStatus.RUNNING):
                analysis.request_run(
                    project_id=project_id, job_id=job_id,
                    charge=analysis_run_charge(http_request),
                )
            return _analysis_run_state(project_id, job_id)
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/projects/{project_id}/analysis/jobs/{job_id}/run",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def get_analysis_run(project_id: str, job_id: str) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            return _analysis_run_state(project_id, job_id)
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post(
        "/projects/{project_id}/analysis/candidates/{candidate_id}/promote",
        responses=_owned(_ERRORS_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def promote_candidate(
        project_id: str, candidate_id: str,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            project = core_sot.get_project(project_id=project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if project.archived:
            raise HTTPException(status_code=409, detail="project is archived")
        try:
            candidate = analysis.get_candidate(
                project_id=project_id, candidate_id=candidate_id
            )
            result = memory.promote_candidate(
                project_id=project_id,
                candidate=candidate,
                mode=PromotionMode.MANUAL,
            )
        except (AnalysisNotFound, MemoryNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # A2=B: 원고가 아니라 **기억**을 바꾼 사용자 판단. memory 는 append-only 라
        # 잘못 승격해도 과거가 남으므로, 되돌리기 가장 어려운 종류다.
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="candidate_promoted", target_type="candidate",
            target_id=candidate_id,
        )
        return {
            "memory": _memory_payload(result.memory),
            "idempotent_replay": result.idempotent_replay,
        }

    def _candidate_review_payload(result) -> dict[str, object]:
        return {
            "candidate_id": result.candidate_id,
            "status": str(result.status),
            "memory_id": result.memory_id,
            "idempotent_replay": result.idempotent_replay,
        }

    def _candidate_edit_payload(result) -> dict[str, object]:
        return {
            "original_candidate_id": result.original_candidate_id,
            "candidate_id": result.candidate_id,
            "status": str(result.status),
            "memory_id": result.memory_id,
            "idempotent_replay": result.idempotent_replay,
        }

    @app.post(
        "/projects/{project_id}/analysis/candidates/{candidate_id}/confirm",
        responses=_owned(_ERRORS_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def confirm_candidate(
        project_id: str, candidate_id: str,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # Phase 6 (v1.6.61): approve → confirmed + promotion + de-index + resolve.
        try:
            _require_project_exists(project_id)
            result = candidate_review.confirm(
                project_id=project_id, candidate_id=candidate_id
            )
        except (AnalysisNotFound, MemoryNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidCandidateStateTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="candidate_confirmed", target_type="candidate",
            target_id=candidate_id, after=str(result.status),
        )
        return _candidate_review_payload(result)

    @app.post(
        "/projects/{project_id}/analysis/candidates/{candidate_id}/reject",
        responses=_owned(_ERRORS_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def reject_candidate(
        project_id: str, candidate_id: str,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # Phase 6 (v1.6.61): reject → rejected (no promotion) + de-index + dismiss.
        try:
            _require_project_exists(project_id)
            result = candidate_review.reject(
                project_id=project_id, candidate_id=candidate_id
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidCandidateStateTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="candidate_rejected", target_type="candidate",
            target_id=candidate_id, after=str(result.status),
        )
        return _candidate_review_payload(result)

    @app.post(
        "/projects/{project_id}/analysis/candidates/{candidate_id}/edit",
        responses=_owned(_ERRORS_400_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def edit_candidate(
        project_id: str, candidate_id: str, body: EditCandidateRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # Phase 6 (v1.6.66): edit → new confirmed candidate version + promotion +
        # de-index of the superseded original + resolve. The edited payload is
        # revalidated against the candidate_type schema (invalid → 400); editing a
        # non-needs_review candidate is a 409.
        try:
            _require_project_exists(project_id)
            result = candidate_review.edit(
                project_id=project_id,
                candidate_id=candidate_id,
                payload=body.payload,
            )
        except (AnalysisNotFound, MemoryNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidCandidateStateTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidAnalysisCandidate as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="candidate_edited", target_type="candidate",
            target_id=candidate_id,
        )
        return _candidate_edit_payload(result)

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/auto-promote",
              responses=_owned(_ERRORS_404_STORAGE),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def auto_promote_job(
        project_id: str, job_id: str,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            candidates = analysis.list_candidates(
                project_id=project_id, job_id=job_id
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # ``promoted`` reports only memories newly created by this call. A
        # candidate already promoted (a re-run of the gate) replays idempotently
        # and is excluded, so the count stays consistent with the idempotency
        # semantics instead of growing on every re-call.
        promoted = []
        for candidate in candidates:
            if candidate.status is not AnalysisCandidateStatus.NEEDS_REVIEW:
                continue
            try:
                result = memory.auto_promote_candidate(
                    project_id=project_id, candidate=candidate
                )
            except MemoryNotFound as exc:
                # SoT v1.7.35 D3. Defensive: promote_candidate raises this on a
                # project mismatch, which cannot happen here because `candidates`
                # came from list_candidates(project_id=...). Mapped anyway so the
                # branch cannot leak a 500, and mapped to 404 like the sibling
                # manual promote endpoint. It precedes any write for this
                # candidate, so no mint of this iteration is lost.
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except MemoryReindexEnqueueFailed as exc:
                # SoT v1.7.36. A promotion is two writes — the mint, then the
                # reindex outbox — and only the second failed here, so *this*
                # candidate is durably stored too. Reporting it in ``promoted``
                # is what keeps the envelope's promise that the response agrees
                # with the stored state; dropping it (v1.7.35 did) understated the
                # mints by one and made the SoT claim false in this mode.
                promoted.append(_memory_payload(exc.result.memory))
                return JSONResponse(status_code=503, content={
                    "auto_promotion_threshold": memory.auto_promotion_threshold,
                    "promoted": promoted,
                    "promotion_error": str(exc),
                })
            except _STORAGE_ERRORS as exc:
                # SoT v1.7.35 D1=B/D2=A. The loop writes once per candidate with
                # no transaction spanning them, so a store failure at candidate N
                # leaves N-1 canonical mints already durable. They are append-only
                # and are not rolled back, so returning a bare error body would
                # make the response disagree with the stored state — report what
                # this call minted alongside the failure instead.
                #
                # The message names the stage (brief Follow-up #2): reaching here
                # means the mint itself did not happen, which is what tells an
                # operator that ``promoted`` is complete as reported.
                return JSONResponse(status_code=503, content={
                    "auto_promotion_threshold": memory.auto_promotion_threshold,
                    "promoted": promoted,
                    "promotion_error": (
                        f"canonical store failure — this candidate was not minted "
                        f"by this call: {exc}"
                    ),
                })
            if result is not None and not result.idempotent_replay:
                promoted.append(_memory_payload(result.memory))
        # 새로 승격된 것이 없으면(전부 replay) 바뀐 것이 없으므로 기록하지 않는다 —
        # A7=A 의 "결과를 안 뒤에 쓴다"를 이 경로에서 구체화한 것이다.
        #
        # ★ 알려진 공백: 위 두 503 partial envelope 경로는 mint 가 durable 한데도
        # 기록하지 않는다. 그 자리에 record 를 넣으면 부분 실패의 응답 계약(무엇이
        # 저장됐는지 envelope 이 말한다)과 로그가 두 정본이 되므로, 소비 시점에
        # 조인하는 A8=A 와 같은 이유로 미룬다.
        if promoted:
            activity.record(
                project_id=project_id, actor_user_id=current.id,
                action="candidates_auto_promoted", target_type="analysis_job",
                target_id=job_id, after=str(len(promoted)),
            )
        return {
            "auto_promotion_threshold": memory.auto_promotion_threshold,
            "promoted": promoted,
        }

    def _prior_memory_item_payload(item) -> dict[str, object]:
        return {
            "memory_id": item.memory_id,
            "memory_type": item.memory_type.value,
            "value": dict(item.value),
            "status": item.status.value,
            "version": item.version,
            "source_ref_ids": list(item.source_ref_ids),
            "match_reason": item.match_reason,
            "scope": _scope_payload(item.scope),
        }

    def _analysis_context_payload(package, gate) -> dict[str, object]:
        return {
            "package": {
                "project_id": package.project_id,
                "purpose": package.purpose.value,
                "status": package.status,
                "degraded": package.degraded,
                "token_estimate_total": package.token_estimate_total,
                "prior_memories": [
                    _prior_memory_item_payload(item)
                    for item in package.prior_memories
                ],
            },
            "gate": {
                "decision": gate.decision,
                "findings": [
                    {"check": finding.check, "detail": finding.detail}
                    for finding in gate.findings
                ],
            },
        }

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/context",
              responses=_owned(_ERRORS_404),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def analysis_context_endpoint(
        project_id: str, job_id: str
    ) -> dict[str, object]:
        # Job-aware entry surface (D4=B): derive the coarse candidate group
        # (the memory_types this job produced) and search prior canonical
        # memories of those types, excluding this job's own memories (F4).
        try:
            _require_project_exists(project_id)
            job = analysis.get_job(project_id=project_id, job_id=job_id)
            candidates = analysis.list_candidates(
                project_id=project_id, job_id=job_id
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        memory_types = tuple(
            dict.fromkeys(candidate.candidate_type for candidate in candidates)
        )
        # needs is fixed to (PRIOR_MEMORY,) here, so the service request is
        # always valid — no InvalidAnalysisContextRequest→400 branch to add
        # (the request validation is a service-level contract, locked at that
        # layer). Only job/project 404 is reachable from this endpoint.
        request = AnalysisContextRequest(
            project_id=project_id,
            needs=(ContextNeed.PRIOR_MEMORY,),
            memory_types=memory_types,
            exclude_job_id=job.id,
        )
        package = analysis_context.build_prior_memory_package(request)
        gate = evaluate_analysis_context_gate(package=package, request=request)
        return _analysis_context_payload(package, gate)

    def _action_proposal_payload(proposal) -> dict[str, object]:
        return {
            "candidate_id": proposal.candidate_id,
            "candidate_type": proposal.candidate_type.value,
            "action": proposal.action.value,
            "matched_memory_id": proposal.matched_memory_id,
            "rationale": proposal.rationale,
        }

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/compare",
              responses=_owned(_BILLABLE_404_502_CONFIG),
              dependencies=_REQUIRE_PROJECT_OWNER_BILLABLE)
    async def analysis_compare_endpoint(
        project_id: str, job_id: str
    ) -> dict[str, object]:
        # Phase 2B.3 (D7): compare a job's candidates against canonical memory
        # and return one action proposal per candidate (proposal only — no
        # memory write, D4=A).
        try:
            _require_project_exists(project_id)
            job = analysis.get_job(project_id=project_id, job_id=job_id)
            candidates = analysis.list_candidates(
                project_id=project_id, job_id=job_id
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # Observability seam C (증분 C): one record per judge turn. The scope
        # ties a job's whole compare run together — N matched pairs leave N
        # rows under this one correlation_id, plus a repair row where the first
        # verdict was not JSON. Deterministic proposals (no match / duplicate)
        # call no provider and so leave nothing, without special handling.
        with llm_call_scope(llm_call_audit, project_id=project_id,
                            correlation_id=job.id) as scope:
            try:
                proposals = await compare.compare_job(
                    project_id=project_id, job_id=job.id, candidates=candidates
                )
            except CompareJudgeNotConfigured as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except InvalidJudgeResult as exc:
                # The judge answered and repair still failed to parse — the
                # domain's final rejection of that last answer (owner decision
                # 2026-07-26, D4). Recovered first attempts keep ``success``:
                # only the last call is touched, so the repair-frequency signal
                # (two rows under one correlation_id) stays intact.
                scope.reclassify_last_as_parse_error(type(exc).__name__)
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            except ProviderError as exc:
                # A Gateway/provider failure during the matched-pair judge turn
                # (timeout/unavailable/5xx) is an LLM error → 502, applying the
                # v1.6.34 error taxonomy to this endpoint. Without this the
                # ProviderError raised by GatewayGenerateProvider propagates as an
                # unhandled 500. Already recorded by the decorator with its
                # taxonomy intact. 창 가드 거부만 4xx로 갈라진다(K-3).
                raise HTTPException(status_code=_provider_error_status(exc),
                                    detail=str(exc)) from exc
        return {
            "job_id": job.id,
            "proposals": [_action_proposal_payload(p) for p in proposals],
        }

    def _applied_proposal_payload(applied) -> dict[str, object]:
        return {
            "candidate_id": applied.candidate_id,
            "action": applied.action.value,
            "outcome": applied.outcome.value,
            "memory_id": applied.memory_id,
            "superseded_memory_id": applied.superseded_memory_id,
            "version": applied.version,
            "idempotent_replay": applied.idempotent_replay,
        }

    def _review_queue_entry_payload(entry) -> dict[str, object]:
        return {
            "id": entry.id,
            "job_id": entry.job_id,
            "candidate_id": entry.candidate_id,
            "candidate_type": entry.candidate_type.value,
            "action": entry.action.value,
            "matched_memory_id": entry.matched_memory_id,
            "rationale": entry.rationale,
            "status": entry.status.value,
        }

    @app.post("/projects/{project_id}/analysis/jobs/{job_id}/apply",
              responses=_owned(_ERRORS_400_404),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def analysis_apply_endpoint(
        project_id: str, job_id: str, request: ApplyMemoryRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # Phase 2B.4 (D1=A/D6=A): apply reviewed compare proposals to the
        # canonical memory store. Deterministic writes only — the proposals
        # carry the already-decided action labels (no LLM here). Safe actions
        # (create/update/add_evidence/no_change) are applied; conflict is
        # review-only (D7).
        try:
            _require_project_exists(project_id)
            job = analysis.get_job(project_id=project_id, job_id=job_id)
            candidates = analysis.list_candidates(
                project_id=project_id, job_id=job_id
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        proposals: list[ActionProposal] = []
        by_id = {candidate.id: candidate for candidate in candidates}
        for body in request.proposals:
            candidate = by_id.get(body.candidate_id)
            if candidate is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"candidate {body.candidate_id} is not part of this job",
                )
            try:
                action = CompareAction(body.action)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=f"unknown action {body.action!r}"
                ) from exc
            proposals.append(
                ActionProposal(
                    candidate_id=body.candidate_id,
                    candidate_type=candidate.candidate_type,
                    action=action,
                    matched_memory_id=body.matched_memory_id,
                    rationale="",
                )
            )

        try:
            applied = apply_service.apply_proposals(
                project_id=project_id,
                proposals=tuple(proposals),
                candidates=candidates,
            )
        except MemoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (MissingMatchedMemory, MemoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except MemoryApplyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="compare_actions_applied", target_type="analysis_job",
            target_id=job.id, after=str(len(applied)),
        )
        return {
            "job_id": job.id,
            "applied": [_applied_proposal_payload(a) for a in applied],
        }

    @app.get("/projects/{project_id}/analysis/review-queue",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def analysis_review_queue_endpoint(project_id: str) -> dict[str, object]:
        # 2B.4 follow-up: list the project's open review-only (conflict) entries
        # persisted by apply, so an unresolved conflict is observable/reconcilable
        # (docs/plans/02b-4-review-queue-persistence-decisions.md, D2).
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        entries = review_queue.list_open(project_id)
        return {
            "project_id": project_id,
            "entries": [_review_queue_entry_payload(e) for e in entries],
        }

    @app.post(
        "/projects/{project_id}/analysis/review-queue/{entry_id}/reconcile",
        responses=_owned(_ERRORS_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def reconcile_character_conflict(
        project_id: str, entry_id: str, request: ReconcileCharacterRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            action = ReconciliationAction(request.action)
            result = character_reconciliation.reconcile(
                project_id=project_id, entry_id=entry_id, action=action
            )
        except (NotFound, AnalysisNotFound, MemoryNotFound, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (MemoryError, InvalidCandidateStateTransition) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="review_queue_reconciled", target_type="review_queue_entry",
            target_id=result.entry_id, after=result.action.value,
        )
        return {
            "entry_id": result.entry_id,
            "action": result.action.value,
            "memory_id": result.memory_id,
            "superseded_memory_id": result.superseded_memory_id,
            "idempotent_replay": result.idempotent_replay,
        }

    def _review_source_pointer(project_id: str, source_ref_id: str) -> dict[str, object]:
        try:
            ref = core_sot.get_source_ref(
                project_id=project_id, source_ref_id=source_ref_id
            )
        except NotFound:
            return {"source_ref_id": source_ref_id, "status": "missing"}
        return {
            "source_ref_id": ref.id,
            "status": "resolved",
            "snapshot_id": ref.snapshot_id,
            "block_id": ref.block_id,
            "start_offset": ref.start_offset,
            "end_offset": ref.end_offset,
            "quote": ref.quote,
            "content_hash": ref.content_hash,
        }

    def _affordance_payload(affordance) -> dict[str, object]:
        return {
            "action": affordance.action,
            "eligible": affordance.eligible,
            "reason": affordance.reason,
        }

    def _identity_group_payload(summary) -> dict[str, object] | None:
        # 정체성 그룹 Slice 3 — additive group metadata. ungrouped는 null.
        # 기존 개별 item 필드·detail 경계는 개별 후보 기준으로 무변이다.
        # Slice 6(브리프 D1=A) — `group_revision`은 이 표의 유일한 **요청
        # 입력**이다: 그룹 승인 body `expected_revision`의 조달 경로가 여기뿐이고
        # (H3가 409 detail 분기를 금지한다), 값은 살아 있는 그룹의 것 그대로다.
        if summary is None:
            return None
        return {
            "group_id": summary.group_id,
            "group_size": len(summary.member_ids),
            "group_status": summary.status.value,
            "group_revision": summary.revision,
            "group_member_ids": list(summary.member_ids),
            "identity_rationale_summary": summary.rationale_summary,
        }

    def _review_inbox_payload(item, *, include_detail: bool) -> dict[str, object]:
        candidate = item.candidate
        payload: dict[str, object] = {
            "candidate_id": candidate.id,
            "job_id": candidate.job_id,
            "candidate_type": candidate.candidate_type.value,
            "status": candidate.status.value,
            "confidence": candidate.confidence,
            "provenance": candidate.provenance.value,
            "conflict_count": len(item.conflicts),
            # Dogfood 2026-09-02: the inbox is an action surface, so the list
            # carries the candidate summary instead of forcing one detail trip
            # per approval/rejection decision.
            "payload": dict(candidate.payload),
            # v1.6.67: available review actions per item (list + detail, D3).
            "actions": [
                _affordance_payload(a) for a in candidate_affordances()
            ],
            # 정체성 그룹 Slice 3: 목록 렌더에 필요한 group 최소값(ungrouped null).
            "identity_group": _identity_group_payload(item.identity_group),
        }
        if include_detail:
            payload.update({
                "source_refs": [
                    _review_source_pointer(candidate.project_id, source_ref_id)
                    for source_ref_id in candidate.source_ref_ids
                ],
                "conflicts": [
                    {
                        "entry_id": conflict.entry.id,
                        "action": conflict.entry.action.value,
                        "rationale": conflict.entry.rationale,
                        "matched_memory": (
                            _memory_payload(conflict.matched_memory)
                            if conflict.matched_memory is not None else None
                        ),
                        "diff": [
                            {"field": diff.field, "before": diff.before,
                             "after": diff.after}
                            for diff in conflict.diff
                        ],
                        "actions": [
                            _affordance_payload(a)
                            for a in conflict_affordances(conflict)
                        ],
                    }
                    for conflict in item.conflicts
                ],
            })
        return payload

    @app.get("/projects/{project_id}/analysis/review-inbox",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def list_review_inbox(
        project_id: str,
        limit: int = Query(
            REVIEW_INBOX_PAGE_DEFAULT, ge=1, le=REVIEW_INBOX_PAGE_MAX,
            description="항목(그룹 하나 또는 후보 하나) 수",
        ),
        after: str | None = Query(
            None, description="이전 응답의 next_cursor",
        ),
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        page = review_inbox.list_page(
            project_id=project_id, limit=limit, after=after,
        )
        return {
            "project_id": project_id,
            "items": [
                _review_inbox_payload(item, include_detail=False)
                for item in page.items
            ],
            "next_cursor": page.next_cursor,
            "gate_findings": [
                _gate_finding_payload(finding)
                for finding in gate_findings.list_open(project_id)
            ],
        }

    # /{candidate_id} 보다 먼저 등록한다 — 아니면 "summary" 가 후보 id 로 잡힌다.
    @app.get("/projects/{project_id}/analysis/review-inbox/summary",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def review_inbox_summary(project_id: str) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "project_id": project_id,
            "candidate_count": review_inbox.count(project_id=project_id),
            "gate_finding_count": len(gate_findings.list_open(project_id)),
        }

    @app.get("/projects/{project_id}/analysis/review-inbox/{candidate_id}",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def get_review_inbox_item(
        project_id: str, candidate_id: str
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            item = review_inbox.get_item(
                project_id=project_id, candidate_id=candidate_id
            )
        except (NotFound, ReviewInboxNotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _review_inbox_payload(item, include_detail=True)

    @app.post(
        "/projects/{project_id}/analysis/review-inbox/groups/{group_id}/correct-name",
        responses=_owned(_ERRORS_400_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def correct_review_inbox_group_name(
        project_id: str, group_id: str, body: CorrectGroupNameRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            result = await identity_group_review.correct_group_name(
                project_id=project_id, group_id=group_id,
                expected_revision=body.expected_revision, name=body.name,
            )
        except (CandidateIdentityGroupNotFoundError, AnalysisNotFound,
                NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GroupNameCorrectionInvalid as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (CandidateIdentityGroupRevisionMismatch,
                GroupNameCorrectionConflict, InvalidCandidateStateTransition) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if result.corrected_ids:
            activity.record(
                project_id=project_id, actor_user_id=current.id,
                action="identity_group_name_corrected",
                target_type="candidate_identity_group", target_id=group_id,
                after=f"corrected={len(result.corrected_ids)}",
            )
        return {
            "group_id": result.group_id,
            "group_revision": result.group_revision,
            "corrected_ids": list(result.corrected_ids),
            "merged_group_id": result.merged_group_id,
        }

    @app.post(
        "/projects/{project_id}/analysis/candidates/{candidate_id}/homonym-tag",
        responses=_owned(_ERRORS_400_404_409),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def tag_candidate_homonym(
        project_id: str, candidate_id: str, body: TagHomonymRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # 동명이인 브리프 D2=C1(2026-12-06): 검토 대기 인물 후보에 태그를 붙인
        # 새 대기 버전을 만들고 이름 키로 다시 묶는다. 승인은 하지 않는다.
        try:
            _require_project_exists(project_id)
            result = await identity_group_review.tag_homonym(
                project_id=project_id, candidate_id=candidate_id,
                homonym_tag=body.homonym_tag,
            )
        except (AnalysisNotFound, NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidCandidateStateTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidAnalysisCandidate as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not result.idempotent_replay:
            activity.record(
                project_id=project_id, actor_user_id=current.id,
                action="candidate_homonym_tagged",
                target_type="candidate", target_id=candidate_id,
                after=f"candidate={result.candidate_id}",
            )
        return {
            "original_candidate_id": result.original_candidate_id,
            "candidate_id": result.candidate_id,
            "group_id": result.group_id,
            "idempotent_replay": result.idempotent_replay,
        }

    @app.post(
        "/projects/{project_id}/analysis/review-inbox/groups/{group_id}/reject",
        responses=_owned(_ERRORS_404),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def reject_review_inbox_group(
        project_id: str, group_id: str,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # 정체성 그룹 Slice 4 — 그룹 거절 배치 판단. terminal 멤버는 skip하고
        # needs_review만 개별 reject 경로로 거절한다(부수효과·멱등은 그 경로의
        # 것). closed 그룹은 읽기면 정본과 같은 이유로 404다.
        try:
            _require_project_exists(project_id)
            result = identity_group_review.reject_group(
                project_id=project_id, group_id=group_id
            )
        except (CandidateIdentityGroupNotFoundError, AnalysisNotFound,
                NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # 브리프 A안(2026-09-04): 배치 검토 판단은 그룹 행 1줄, 변경≥1일 때만
        # — 일괄 승격(`if promoted:`)과 같은 모양. 재전송은 행을 남기지 않는다.
        if result.rejected:
            activity.record(
                project_id=project_id, actor_user_id=current.id,
                action="identity_group_rejected",
                target_type="candidate_identity_group",
                target_id=group_id,
                after=(f"rejected={len(result.rejected)}, "
                       f"skipped={len(result.skipped)}"),
            )
        return {
            "group_id": group_id,
            "rejected": list(result.rejected),
            "skipped": list(result.skipped),
            "idempotent_replay": result.idempotent_replay,
        }

    def _approval_step_payload(step) -> dict[str, object]:
        return {
            "candidate_id": step.candidate_id,
            "status": step.status.value,
            "action": step.action,
            "memory_id": step.memory_id,
            "version": step.version,
            "error": step.error,
        }

    def _group_approval_payload(group_id, job, progress) -> dict[str, object]:
        # 끝난 잡은 그 패스의 결과 스냅샷을, 진행 중인 잡은 같은 revision 의 진행
        # 문서를 보여 준다(step 마다 저장되므로 멤버별 진행이 보인다).
        result = job.result if job is not None else None
        if result is not None:
            revision = result.expected_revision
            canonical = result.canonical_memory_id
            steps = result.steps
        elif (job is not None and progress is not None
              and progress.expected_revision == job.expected_revision):
            revision = job.expected_revision
            canonical = progress.canonical_memory_id
            steps = progress.steps
        else:
            revision = job.expected_revision if job is not None else None
            canonical, steps = None, ()
        return {
            "group_id": group_id,
            "status": job.status.value if job is not None else None,
            "error": job.error if job is not None else None,
            "error_detail": job.error_detail if job is not None else None,
            "expected_revision": revision,
            "canonical_memory_id": canonical,
            "steps": [_approval_step_payload(step) for step in steps],
            "idempotent_replay": (
                result.changed == 0 if result is not None else None
            ),
            "queued_at": (
                job.queued_at.isoformat() if job is not None else None
            ),
            "finished_at": (
                job.finished_at.isoformat()
                if job is not None and job.finished_at is not None else None
            ),
        }

    @app.post(
        "/projects/{project_id}/analysis/review-inbox/groups/{group_id}/approve",
        status_code=202,
        responses=_owned(_BILLABLE_404_409_JUDGE),
        dependencies=_REQUIRE_PROJECT_OWNER_BILLABLE,
    )
    async def approve_review_inbox_group(
        project_id: str, group_id: str, request: ApproveGroupRequest,
        current=Depends(require_authenticated_user),
    ) -> dict[str, object]:
        # 정체성 그룹 Slice 5(그룹 승인, D1=A·D2=A·D3=A·D4=A)의 패스를
        # **비동기 잡으로 접수**한다(2026-12-04 브리프 D1~D4=A). 동기 패스가 LLM
        # 지연으로 프록시 100초 상한을 넘겨 524 를 냈기 때문이다. LLM 없이
        # 판정되는 거부(404·409·503)는 접수 전에 응답하고, 패스·활동 로그·감사
        # scope·과금은 워커(GroupApprovalJobRunner)가 맡는다. 202 는 요청 경로에서
        # 과금되지 않는다(Q1-b=A) — 시행 dependency 는 허용 검사(402/429)로 남는다.
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            job = identity_group_review.request_approval(
                project_id=project_id, group_id=group_id,
                expected_revision=request.expected_revision,
                requested_by=current.id,
            )
        except CandidateIdentityGroupRevisionMismatch as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except CompareJudgeNotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (CandidateIdentityGroupNotFoundError, AnalysisNotFound,
                NotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _, progress = identity_group_review.approval_state(
            project_id=project_id, group_id=group_id
        )
        return _group_approval_payload(group_id, job, progress)

    @app.get(
        "/projects/{project_id}/analysis/review-inbox/groups/{group_id}/approval",
        responses=_owned(_ERRORS_404),
        dependencies=_REQUIRE_PROJECT_OWNER,
    )
    async def get_review_inbox_group_approval(
        project_id: str, group_id: str
    ) -> dict[str, object]:
        # 그룹 승인 잡의 조회면(2026-12-04 D2=A) — 키는 group_id 하나다. 접수된
        # 적 없는 그룹은 404 가 아니라 ``status: null`` 이다(검토함이 그룹마다
        # 진행 중인 잡을 찾는 읽기라, 없음이 정상값이다).
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        job, progress = identity_group_review.approval_state(
            project_id=project_id, group_id=group_id
        )
        return _group_approval_payload(group_id, job, progress)

    def _gate_finding_payload(finding) -> dict[str, object]:
        return {
            "id": finding.id, "origin": "context_gate",
            "status": finding.status.value, "check": finding.check,
            "detail": finding.detail, "query": finding.query,
            "purpose": finding.purpose, "needs": list(finding.needs),
            "pointer_ids": list(finding.pointer_ids),
            "request_fingerprint": finding.request_fingerprint,
            "result_fingerprint": finding.result_fingerprint,
            "created_at": finding.created_at.isoformat(),
            "terminal_at": (
                finding.terminal_at.isoformat()
                if finding.terminal_at is not None else None
            ),
            "actions": [
                _affordance_payload(a)
                for a in gate_finding_affordances(
                    is_open=finding.status is GateFindingStatus.OPEN
                )
            ],
        }

    @app.get("/projects/{project_id}/analysis/gate-findings",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def list_gate_findings(project_id: str) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project_id": project_id, "gate_findings": [
            _gate_finding_payload(finding)
            for finding in gate_findings.list_open(project_id)
        ]}

    @app.get("/projects/{project_id}/analysis/gate-findings/{finding_id}",
             responses=_owned(_ERRORS_404),
             dependencies=_REQUIRE_PROJECT_OWNER)
    async def get_gate_finding(project_id: str, finding_id: str):
        try:
            _require_project_exists(project_id)
            finding = gate_findings.get(
                project_id=project_id, finding_id=finding_id
            )
        except (NotFound, GateFindingNotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _gate_finding_payload(finding)

    async def _transition_gate_finding(
        project_id: str, finding_id: str, target: GateFindingStatus
    ) -> dict[str, object]:
        try:
            _require_project_exists(project_id)
            finding, replay = gate_findings.transition(
                project_id=project_id, finding_id=finding_id, target=target
            )
        except (NotFound, GateFindingNotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidGateFindingTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"finding": _gate_finding_payload(finding),
                "idempotent_replay": replay}

    @app.post("/projects/{project_id}/analysis/gate-findings/{finding_id}/resolve",
              responses=_owned(_ERRORS_404_409),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def resolve_gate_finding(
        project_id: str, finding_id: str,
        current=Depends(require_authenticated_user),
    ):
        payload = await _transition_gate_finding(
            project_id, finding_id, GateFindingStatus.RESOLVED
        )
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="gate_finding_resolved", target_type="gate_finding",
            target_id=finding_id, after=str(GateFindingStatus.RESOLVED),
        )
        return payload

    @app.post("/projects/{project_id}/analysis/gate-findings/{finding_id}/dismiss",
              responses=_owned(_ERRORS_404_409),
              dependencies=_REQUIRE_PROJECT_OWNER)
    async def dismiss_gate_finding(
        project_id: str, finding_id: str,
        current=Depends(require_authenticated_user),
    ):
        payload = await _transition_gate_finding(
            project_id, finding_id, GateFindingStatus.DISMISSED
        )
        activity.record(
            project_id=project_id, actor_user_id=current.id,
            action="gate_finding_dismissed", target_type="gate_finding",
            target_id=finding_id, after=str(GateFindingStatus.DISMISSED),
        )
        return payload
