"""Repository boundary for Phase 2A analysis state."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateType,
    AnalysisJob,
    AnalysisRunRequest,
    AnalysisTask,
)


class DuplicateAnalysisCandidateRequest(RuntimeError):
    """Raised when a candidate idempotency key is already committed.

    Defined at the repository boundary so storage-agnostic callers (service,
    runner) can map it without depending on a concrete adapter.
    """


class AnalysisRepository(Protocol):
    def next_job_id(self) -> str: ...

    def next_task_id(self) -> str: ...

    def next_candidate_id(self) -> str: ...

    def get_job(self, job_id: str) -> AnalysisJob | None: ...

    def find_job_request(
        self, project_id: str, snapshot_id: str, idempotency_key: str
    ) -> str | None: ...

    def list_jobs_for_snapshots(
        self, project_id: str, snapshot_ids: tuple[str, ...]
    ) -> tuple[AnalysisJob, ...]:
        """스냅샷 여러 개의 job 을 한 번에 — 원고 목록이 원고마다 왕복하지 않게."""

    def put_job(self, job: AnalysisJob) -> None: ...

    def update_job(self, job: AnalysisJob) -> None: ...

    def get_task(self, task_id: str) -> AnalysisTask | None: ...

    def find_task_request(
        self, project_id: str, job_id: str, candidate_type: AnalysisCandidateType
    ) -> str | None: ...

    def put_task(self, task: AnalysisTask) -> None: ...

    def get_candidate(self, candidate_id: str) -> AnalysisCandidate | None: ...

    def find_candidate_request(
        self, project_id: str, task_id: str, logical_key: str
    ) -> str | None: ...

    def put_candidate(
        self, candidate: AnalysisCandidate, *, logical_key: str
    ) -> None: ...

    def put_candidates(
        self, candidates: Sequence[tuple[AnalysisCandidate, str]]
    ) -> None: ...

    def update_candidate(self, candidate: AnalysisCandidate) -> None: ...

    def list_candidates_for_job(
        self, project_id: str, job_id: str
    ) -> tuple[AnalysisCandidate, ...]: ...

    def list_needs_review_candidates(
        self, project_id: str
    ) -> tuple[AnalysisCandidate, ...]: ...

    def list_needs_review_after(
        self, project_id: str, after: str | None, limit: int
    ) -> tuple[AnalysisCandidate, ...]:
        """id 가 ``after`` 보다 큰 needs_review 후보를 id 순으로 ``limit`` 개."""

    def list_needs_review_candidate_ids(self, project_id: str) -> tuple[str, ...]:
        """needs_review 후보 id 만 — 개수용(문서 본문을 읽지 않는다)."""

    def list_candidates_by_ids(
        self, project_id: str, candidate_ids: tuple[str, ...]
    ) -> tuple[AnalysisCandidate, ...]:
        """id 로 후보 여럿 — 없거나 다른 프로젝트 id 는 빠진다."""

    # 분석 실행 요청(2026-12-04 브리프 D2=A) — 분석 그래프의 일부라 같은
    # 저장소가 갖고 ``purge_project`` 가 함께 지운다.
    def enqueue_run(self, request: AnalysisRunRequest) -> AnalysisRunRequest:
        """활성(queued·running) 요청이 없을 때만 새로 넣는다. 있으면 그것을 돌려준다."""
        ...

    def get_run(self, job_id: str) -> AnalysisRunRequest | None: ...

    def claim_next_run(
        self, *, now: datetime, stale_before: datetime
    ) -> AnalysisRunRequest | None:
        """queued 이거나 lease 가 만료된 running 하나를 원자적으로 running 으로 집는다."""
        ...

    def finish_run(self, request: AnalysisRunRequest) -> bool:
        """집은 ``claimed_at`` 이 그대로일 때만 쓴다(가로채인 실행의 늦은 완료는 버린다)."""
        ...

    def purge_project(self, project_id: str) -> None: ...
