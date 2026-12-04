"""그룹 승인 잡의 실행부 (2026-12-04 비동기 잡 브리프 D1=A·D3=A).

동기 승인 API 가 LLM 지연으로 프록시 100초 상한을 넘겨 524 를 내던 경로를
워커로 옮긴다. **하는 일은 Slice 5 승인 패스 그대로다** — ``approve_group`` 을
부르고, 요청 경로에 있던 세 가지(LLM 감사 scope·활동 로그 1행·과금)를 잡 완료
시점으로 옮길 뿐이다.

- 자동 재시도는 없다(D3=A). 판정 실패는 step 의 ``failed`` 로 남고 잡은 ``done``
  이다. 사람이 다시 누르면 새 잡이 applied 를 건너뛰고 이어간다.
- 패스가 아예 돌지 못한 사유는 잡의 ``error`` 다. 예외를 워커 밖으로 흘리지
  않는다 — 흘리면 잡이 running 으로 남아 lease 만료마다 같은 실패를 반복한다.
- 과금은 요청 경로와 같은 규칙이다(Q1-a=A): 패스가 끝났고 provider 를 실제로
  불렀을 때만 1회. 키는 접수마다 새로 만든 ``request_id`` 라 lease 재차지로 같은
  잡이 다시 돌아도 원장은 한 행이다.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from services.application.app.analysis.compare import CompareJudgeNotConfigured
from services.application.app.analysis.identity_group_approvals import (
    CandidateIdentityGroupApprovalService,
    GroupApprovalJob,
    GroupApprovalJobResult,
)
from services.application.app.analysis.identity_group_review import (
    CandidateIdentityGroupReviewService,
    GroupApproveResult,
)
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupNotFoundError,
    CandidateIdentityGroupRevisionMismatch,
)
from services.application.app.analysis.service import AnalysisNotFound
from services.application.app.api.errors import _STORAGE_ERRORS
from services.application.app.core_sot.service import NotFound
from services.application.app.observability.llm_call_scope import (
    ProviderCallTally,
    llm_call_scope,
    provider_call_tally,
)

logger = logging.getLogger(__name__)

#: 판정 1회가 배포에서 250초까지 관측됐다(2026-12-04). lease 는 패스 전체를 덮어야
#: 한다 — 짧으면 실행 중인 잡을 다른 claim 이 가로채 같은 멤버를 두 번 판정한다.
DEFAULT_CLAIM_TIMEOUT_SECONDS = 900.0


class GroupApprovalJobRunner:
    def __init__(
        self,
        *,
        review: CandidateIdentityGroupReviewService,
        approvals: CandidateIdentityGroupApprovalService,
        llm_call_audit,
        activity,
        charge: Callable[[GroupApprovalJob], None] | None,
        claim_timeout_seconds: float = DEFAULT_CLAIM_TIMEOUT_SECONDS,
    ) -> None:
        self._review = review
        self._approvals = approvals
        self._audit = llm_call_audit
        self._activity = activity
        self._charge = charge
        self._claim_timeout = claim_timeout_seconds

    async def run_next(self) -> dict[str, Any] | None:
        """잡 하나를 claim 해서 끝까지 실행한다. claim 할 잡이 없으면 None."""
        job = self._approvals.claim_next_job(
            claim_timeout_seconds=self._claim_timeout
        )
        if job is None:
            return None
        finished = await self.execute(job)
        return {
            "group_id": finished.group_id,
            "status": finished.status.value,
            "error": finished.error,
        }

    async def execute(self, job: GroupApprovalJob) -> GroupApprovalJob:
        tally = ProviderCallTally()
        result: GroupApproveResult | None = None
        error: str | None = None
        detail: str | None = None
        try:
            with provider_call_tally(tally):
                # 판정 pair 마다 감사 행 — 상관축은 group_id(Slice 5 그대로).
                with llm_call_scope(self._audit, project_id=job.project_id,
                                    correlation_id=job.group_id) as scope:
                    try:
                        result = await self._review.approve_group(
                            project_id=job.project_id, group_id=job.group_id,
                            expected_revision=job.expected_revision,
                        )
                    except CandidateIdentityGroupRevisionMismatch as exc:
                        error, detail = "revision_mismatch", str(exc)
                    except CompareJudgeNotConfigured as exc:
                        error, detail = "judge_not_configured", str(exc)
                    except (CandidateIdentityGroupNotFoundError,
                            AnalysisNotFound, NotFound) as exc:
                        error, detail = "not_found", str(exc)
                    if result is not None and any(
                        step.error == "InvalidJudgeResult" for step in result.steps
                    ):
                        # terminal parse 거부의 재분류 — 마지막 행이 실패한 repair다.
                        scope.reclassify_last_as_parse_error("InvalidJudgeResult")
            if (result is not None and not result.idempotent_replay
                    and job.requested_by is not None):
                self._activity.record(
                    project_id=job.project_id, actor_user_id=job.requested_by,
                    action="identity_group_approved",
                    target_type="candidate_identity_group",
                    target_id=job.group_id,
                    after=(f"applied={result.applied_count}, "
                           f"conflict={result.conflict_count}, "
                           f"skipped={result.skipped_count}"),
                )
        except _STORAGE_ERRORS as exc:
            # step 마다 진행을 저장하므로 다시 누르면 이어간다(Slice 5 그대로).
            logger.exception("group approval %s hit a storage failure",
                             job.group_id)
            error, detail = "storage_unavailable", str(exc)
        except Exception as exc:  # noqa: BLE001 — 잡을 running 으로 남기지 않는다
            logger.exception("group approval %s failed unexpectedly",
                             job.group_id)
            error, detail = "internal_error", type(exc).__name__
        finished = self._approvals.finish_job(
            job,
            result=None if result is None else GroupApprovalJobResult(
                expected_revision=result.expected_revision,
                canonical_memory_id=result.canonical_memory_id,
                steps=result.steps, changed=result.changed,
            ),
            error=error, error_detail=detail,
        )
        if result is not None and tally.provider_calls > 0 and self._charge:
            self._charge(job)
        return finished
