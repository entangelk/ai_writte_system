"""Async generation execution — the worker's per-job core (async-pad 증분 2b).

Runs one claimed ``WritingGenerationJob`` through the same pipeline the sync
generate endpoint uses (context build → generate) and appends the result to the
scratch store (D1=A) for the pad, then marks the job terminal. Kept separate
from the CLI/loop (``scripts/generation_job_worker.py``) so the execution
contract is unit-testable with a fake provider — no Mongo, no gateway, no daemon.

Failure taxonomy is the ``WritingGenerationJobFailureReason`` contract: each
mapped generate-pipeline exception → its reason, and an outermost catch-all →
``INTERNAL`` so any unmapped fault — generate-pipeline OR a result-persist
failure (the scratch store down after a successful generate) — still reaches a
terminal state (verification H-2 / H-1(2b); otherwise the job livelocks RUNNING
→ reclaim → re-fail, re-running the expensive generate each time).

Reclaim idempotency (verification H-3): a worker that generated then crashed
before marking the job leaves a scratch entry; on reclaim the re-run would
append a second. ``execute_generation_job`` clears this job's prior scratch
(keyed by ``request_id``, reusing the 2a per-request delete) before saving, so
each job leaves at most one scratch entry regardless of reclaims.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from services.llm_gateway.app.errors import ProviderError, ProviderErrorCode
from services.application.app.core_sot.service import NextSceneExists
from services.application.app.context_search.models import (
    ContextBudget,
    ContextNeed,
    ContextSearchPurpose,
    ContextSearchRequest,
    CurrentPosition,
)
from services.application.app.context_search.service import (
    ContextSearchBudgetExceeded,
    ContextSearchFailed,
    ContextSearchService,
    InvalidContextSearchRequest,
)
from services.application.app.writing.generation_job import (
    WritingGenerationJob,
    WritingGenerationJobFailureReason,
    WritingGenerationJobService,
)
from services.application.app.observability.llm_call_audit import LlmCallAuditService
from services.application.app.observability.llm_call_scope import (
    llm_call_scope,
    reclassify_planner_parse_error,
)
from services.application.app.writing.models import (
    NextUnit,
    OutputLength,
    WritingIntent,
    WritingRequest,
    WritingTaskType,
)
from services.application.app.writing.report import InvalidCandidateReport
from services.application.app.writing.report import (
    TEMPLATE as REPORT_SYSTEM_TEMPLATE,
)
from services.application.app.writing.report_budget import derive_context_budget
from services.application.app.writing.scratch import WritingScratchService
from services.application.app.writing.service import WritingError, WritingService

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GenerationCollaborators:
    """The env-configured services the executor drives. Assembled by
    ``main.build_async_generation_collaborators`` (production/worker) or by hand
    (tests)."""

    context_search: ContextSearchService
    writing: WritingService
    scratch: WritingScratchService
    jobs: WritingGenerationJobService
    needs: tuple[ContextNeed, ...]
    # Observability seam C (증분 C, owner decision 2026-07-26 D3). The worker is
    # the one path outside a request that may still open an ``llm_call_scope``:
    # it holds a real ``project_id``/``request_id`` from the claimed job, so
    # which ties the background generation's calls to the accepted request.
    # Optional so hand-assembled test collaborators stay valid; None simply
    # records nothing.
    llm_call_audit: LlmCallAuditService | None = None
    # R-a (오너 2026-07-31). 워커의 생성은 곧바로 self-report로 이어지고 그쪽이 창을
    # 구속하므로, 패키지 예산을 창에서 유도한다. **Optional인 이유는 llm_call_audit과 같다** —
    # 손으로 조립한 테스트 collaborators가 그대로 유효해야 하고, None이면 유도 없이 요청값을
    # 쓴다(종전 동작).
    # 둘 중 하나라도 없으면 유도하지 않는다. 상한 기본값을 여기에 복제하지 않는 것이
    # 의도다 — 리터럴 사본은 main과 워커가 서로 다른 상한을 믿게 만드는 가장 흔한 길이다.
    capabilities: object | None = None
    report_output_cap: int | None = None
    # Phase 8 Slice 8.3 (Q1-b=A, 오너 2026-08-04). **202 는 접수 성공이지 생성
    # 성공이 아니다** — 요청 경로가 202 에서 차감하면 "실패에는 과금하지 않는다"는
    # 오너 정책이 가장 비싼 경로(long 91초)에서만 안 지켜진다. 그래서 원장 행의
    # 주체가 여기다. Optional 인 이유는 위 둘과 같다(손으로 조립한 테스트
    # collaborators 가 그대로 유효해야 한다); None 이면 아무것도 차감하지 않는다.
    quota: object | None = None
    # 다음 장면 자동 생성(오너 2026-12-02). start_next_unit job 이 성공하면 같은 장의
    # 다음 Scene 을 열고 생성문을 그 장면의 **초안**(version 아님)으로 둔다. Optional
    # 인 이유는 위와 같다 — None 이면 장면을 열지 않는다(종전 동작: scratch 만).
    core_sot: object | None = None


def _open_next_scene(
    job: WritingGenerationJob, text: str, c: GenerationCollaborators
) -> str | None:
    """Best-effort: open the next Scene for a succeeded start_next_unit job.

    The generation already succeeded and its text is safe in scratch, so a
    failure here must not fail (or re-run, or un-bill) the job — the pad's
    manual "다음 장면 만들기" button stays the fallback. ``NextSceneExists`` is
    the owner policy (a next Scene appeared while the job ran), not a fault.
    """
    if (
        c.core_sot is None
        or job.intent != WritingIntent.START_NEXT_UNIT.value
        or job.next_unit is None
    ):
        return None
    try:
        scene = c.core_sot.open_next_scene_draft(
            project_id=job.project_id,
            current_draft_id=job.draft_id,
            title=job.next_unit["title"],
            body=text,
            request_id=job.request_id,
        )
    except NextSceneExists:
        return None
    except Exception:  # noqa: BLE001 — see docstring: never fails the job
        _logger.exception("auto next scene failed for job %s", job.id)
        return None
    return scene.id


async def execute_generation_job(
    job: WritingGenerationJob, collaborators: GenerationCollaborators
) -> WritingGenerationJob:
    """Run one claimed (RUNNING) job to a terminal state and return it."""
    c = collaborators
    fail = c.jobs.mark_failed
    reasons = WritingGenerationJobFailureReason
    with llm_call_scope(c.llm_call_audit, project_id=job.project_id,
                        correlation_id=job.request_id) as scope:
        try:
            search_request = ContextSearchRequest(
                project_id=job.project_id,
                purpose=ContextSearchPurpose.WRITING_CONTEXT,
                needs=c.needs,
                query=job.query or job.instruction,
                current_position=CurrentPosition(
                    draft_id=job.draft_id, version_id=job.version_id),
                context_budget=ContextBudget(max_tokens=await derive_context_budget(
                    requested_tokens=job.max_tokens,
                    capabilities=(
                        c.capabilities if c.report_output_cap is not None else None
                    ),
                    report_output_cap=c.report_output_cap or 0,
                    report_system_template=REPORT_SYSTEM_TEMPLATE,
                    # Use the output ceiling saved with this job.
                    candidate_tokens_upper_bound=job.max_output_tokens,
                )),
            )
            package = await c.context_search.build_context_package(search_request)
            candidate = await c.writing.generate(
                request=WritingRequest(
                    request_id=job.request_id,
                    project_id=job.project_id,
                    task_type=WritingTaskType(job.task_type),
                    instruction=job.instruction,
                    draft_excerpt=job.draft_excerpt,
                    intent=WritingIntent(
                        job.intent or WritingIntent.APPEND_CURRENT.value
                    ),
                    next_unit=(
                        NextUnit(**job.next_unit)
                        if job.next_unit is not None else None
                    ),
                    target_text=job.target_text or "",
                    output_length=OutputLength(job.output_length),
                ),
                package=package,
                max_output_tokens=job.max_output_tokens,
            )
            # H-3 + H-1(2b): the result-persist phase lives INSIDE the catch-all so
            # a scratch-write fault (the store down after a successful generate)
            # terminates the job via INTERNAL instead of escaping to crash the worker
            # loop and re-running the expensive generate on every reclaim. H-3 still
            # holds: clear this job's prior (crashed-attempt) scratch before saving,
            # so a reclaim replaces rather than duplicates the pad result.
            c.scratch.clear_accepted_item(
                job.project_id, job.draft_id, job.request_id)
            entry = c.scratch.save(
                project_id=job.project_id,
                draft_id=job.draft_id,
                request_id=job.request_id,
                task_type=candidate.task_type.value,
                output_type=candidate.output_type.value,
                instruction=job.instruction,
                candidate_text=candidate.text,
                intent=job.intent,
                next_unit=job.next_unit,
                version_id=job.version_id,
                target_text=job.target_text,
                target_start=job.target_start,
            )
        except (WritingError, InvalidContextSearchRequest) as exc:
            return fail(job, reason=reasons.INVALID_REQUEST, detail=str(exc))
        except InvalidCandidateReport as exc:
            # Same rule as the sync endpoints (D4): the reporter answered and
            # the domain rejected that answer, so the last row is a parse_error.
            scope.reclassify_last_as_parse_error(type(exc).__name__)
            return fail(job, reason=reasons.INVALID_REPORT, detail=str(exc))
        except ContextSearchBudgetExceeded as exc:
            return fail(job, reason=reasons.CONTEXT_BUDGET_EXCEEDED, detail=str(exc))
        except ContextSearchFailed as exc:
            # Same shared rule the endpoints use — a second copy here is how
            # the worker's policy would drift from theirs (verification H-2).
            reclassify_planner_parse_error(scope, exc)
            return fail(job, reason=reasons.CONTEXT_SEARCH_FAILED,
                        detail=f"{exc.error_type.value}: {exc.detail}")
        except ProviderError as exc:
            # 창 가드 거부는 별도 사유다(K-3, 오너 2026-07-30) — job은 실패하지만 원인은
            # 상류 장애가 아니라 "요청이 창을 넘었다"이고, 재시도는 같은 실패로 끝난다.
            if exc.code is ProviderErrorCode.CONTEXT_WINDOW_EXCEEDED:
                reason = reasons.CONTEXT_WINDOW_EXCEEDED
            elif exc.code is ProviderErrorCode.TIMEOUT:
                reason = reasons.PROVIDER_TIMEOUT
            else:
                reason = reasons.PROVIDER_ERROR
            return fail(job, reason=reason, detail=str(exc))
        except Exception as exc:  # noqa: BLE001 — H-2 catch-all (now covers persist too): never livelock
            return fail(job, reason=reasons.INTERNAL, detail=repr(exc))
        # 8.3 Q1-b=A: **성공한 생성만** 원장에 남는다. 위 모든 실패 경로는 여기에
        # 닿지 않으므로 "실패 무과금"이 구조적으로 성립한다. ``dedupe_key`` 는
        # 요청 경로와 같은 ``request_id`` 라 재전송·retry 가 몇 번을 돌아도 한 행이다.
        #
        # 차감을 mark_succeeded **앞**에 두는 이유: 원장이 실패해도 job 은 성공으로
        # 끝나야 하고(사용자는 결과를 이미 받는다), 그 손실은 charger 안에서 로그로
        # 남는다. 순서를 뒤집으면 그 사이에 크래시한 워커가 재차지 → 재실행으로
        # **같은 생성을 다시 돌린다**.
        next_scene_draft_id = _open_next_scene(job, candidate.text, c)
        if c.quota is not None:
            c.quota.charge(job)
        return c.jobs.mark_succeeded(
            job, result_scratch_id=entry.id,
            next_scene_draft_id=next_scene_draft_id)
