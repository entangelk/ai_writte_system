"""분석 실행 요청의 실행부 (2026-12-04 분석 실행 비동기 잡 브리프 D1~D6=A).

분석 버튼(``POST …/run``)과 최종 저장이 추출·정체성 판정 LLM을 HTTP 요청 안에서
돌아 프록시 100초 상한을 넘기던 경로를 워커로 옮긴다. **하는 일은 종전 runner
그대로다** — ``runner.run_job`` 을 부르고, 요청 경로에 있던 두 가지(LLM 감사 scope·
과금)를 실행 요청의 완료 시점으로 옮길 뿐이다.

- 분석 잡 상태 기계는 그대로다. 실행이 돌다 실패한 것은 runner 가 잡에
  ``failure_reason`` 으로 남기고, 실행 요청은 ``done`` 이다.
- 실행 요청의 ``done`` 은 **정체성 판정까지 끝난 뒤**다(D2=A) — ``run_job`` 은 판정을
  마치고서야 돌아온다.
- 집었을 때 분석 잡이 이미 ``running`` 이면 앞선 실행이 중간에 사라진 것이다(D3=A).
  다시 돌리지 않고 ``interrupted`` 로 닫는다 — 후보 이중 기록·판정 반복을 피하고,
  비싼 추출을 자동으로 다시 사지 않는다. 사람이 "다시 분석"으로 재시도한다.
- 예외를 워커 밖으로 흘리지 않는다 — 흘리면 요청이 running 으로 남아 lease 만료마다
  같은 실패를 반복한다.
- 과금은 요청 경로와 같은 규칙이다(Q1-a=A, D6=A): 이번 실행이 잡을 성공시켰고
  provider 를 실제로 불렀을 때만, 요청이 받은 리터럴·키·확인 여부 그대로 1회.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from services.application.app.analysis.models import (
    AnalysisJobStatus,
    AnalysisRunRequest,
)
from services.application.app.analysis.service import (
    AnalysisNotFound,
    AnalysisService,
)
from services.application.app.api.errors import _STORAGE_ERRORS
from services.application.app.core_sot.service import NotFound
from services.application.app.observability.llm_call_scope import (
    ProviderCallTally,
    llm_call_scope,
    provider_call_tally,
)

logger = logging.getLogger(__name__)

#: 배포 관측 최대 682초(추출+판정, 2026-12-04)의 2.5배. 짧으면 실행 중인 잡을 다른
#: claim 이 가로채 ``interrupted`` 로 닫는다.
DEFAULT_CLAIM_TIMEOUT_SECONDS = 1800.0

INTERRUPTED_DETAIL = (
    "the analysis run was interrupted (worker restart); run the analysis again"
)


class AnalysisRunJobRunner:
    def __init__(
        self,
        *,
        analysis: AnalysisService,
        runner,
        llm_call_audit,
        charge: Callable[[AnalysisRunRequest], None] | None,
        finalize_draft: Callable[[str, str], None] | None = None,
        claim_timeout_seconds: float = DEFAULT_CLAIM_TIMEOUT_SECONDS,
    ) -> None:
        self._analysis = analysis
        self._runner = runner
        self._audit = llm_call_audit
        self._charge = charge
        self._finalize_draft = finalize_draft
        self._claim_timeout = claim_timeout_seconds

    async def run_next(self) -> dict[str, Any] | None:
        """요청 하나를 claim 해서 끝까지 실행한다. claim 할 요청이 없으면 None."""
        run = self._analysis.claim_next_run(
            claim_timeout_seconds=self._claim_timeout
        )
        if run is None:
            return None
        finished = await self.execute(run)
        return {
            "job_id": finished.job_id,
            "status": finished.status.value,
            "error": finished.error,
        }

    async def execute(self, run: AnalysisRunRequest) -> AnalysisRunRequest:
        tally = ProviderCallTally()
        succeeded_here = False
        error: str | None = None
        detail: str | None = None
        try:
            job = self._analysis.get_job(
                project_id=run.project_id, job_id=run.job_id)
            if job.status is AnalysisJobStatus.RUNNING:
                self._analysis.mark_job_interrupted(
                    project_id=run.project_id, job_id=run.job_id,
                    detail=INTERRUPTED_DETAIL,
                )
            elif job.status is AnalysisJobStatus.PENDING:
                if self._runner is None:
                    error = "runner_not_configured"
                    detail = "analysis runner is not configured"
                else:
                    succeeded_here = await self._run(run, tally)
            if (
                self._finalize_draft
                and job.idempotency_key == f"analyze:{job.snapshot_id}"
                and (succeeded_here or job.status is AnalysisJobStatus.SUCCEEDED)
            ):
                self._finalize_draft(run.project_id, job.snapshot_id)
        except (AnalysisNotFound, NotFound) as exc:
            error, detail = "not_found", str(exc)
        except _STORAGE_ERRORS as exc:
            logger.exception("analysis run %s hit a storage failure", run.job_id)
            error, detail = "storage_unavailable", str(exc)
        except Exception as exc:  # noqa: BLE001 — 요청을 running 으로 남기지 않는다
            logger.exception("analysis run %s failed unexpectedly", run.job_id)
            error, detail = "internal_error", type(exc).__name__
        finished = self._analysis.finish_run(
            run, error=error, error_detail=detail)
        if succeeded_here and tally.provider_calls > 0 and self._charge:
            self._charge(run)
        return finished

    async def _run(
        self, run: AnalysisRunRequest, tally: ProviderCallTally
    ) -> bool:
        """잡을 실행한다. 이번 실행이 잡을 성공시켰으면 True.

        runner 는 실패하면 잡을 ``failed`` 로 표시한 뒤 예외를 다시 올린다 — 그
        실패는 잡이 말하므로 여기서 삼킨다. 잡이 ``failed`` 로 닫히지 못한 채 남은
        예외(표시 자체가 실패)만 바깥으로 올려 요청의 ``error`` 가 되게 한다.
        """
        with provider_call_tally(tally):
            # Observability seam C(종전 요청 경로 그대로): 상관축은 job_id.
            with llm_call_scope(self._audit, project_id=run.project_id,
                                correlation_id=run.job_id):
                try:
                    result = await self._runner.run_job(
                        project_id=run.project_id, job_id=run.job_id)
                except Exception:
                    job = self._analysis.get_job(
                        project_id=run.project_id, job_id=run.job_id)
                    if job.status is AnalysisJobStatus.FAILED:
                        return False
                    raise
        return (result.job.status is AnalysisJobStatus.SUCCEEDED
                and not result.job_idempotent_replay)
