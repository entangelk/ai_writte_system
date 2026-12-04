"""정체성 그룹 승인의 단계별 진행 저장(정체성 그룹 Slice 5, 2026-09-04).

그룹 승인은 한 번의 조작이 여러 멤버에 걸치는 **오케스트레이션**이다 — 계획
문서가 "각 member step은 ``pending|applied|conflict|failed|skipped`` 상태와 결과
memory/version id를 저장한다. 재시도는 ``applied`` step을 재실행하지 않는다"를
명시한다(착수 브리프 "계획·선례가 이미 묶은 것" — member 행 확장은 Slice 4의
member 수명 리터럴과 충돌하므로 신규 상태 저장이다).

저장 모양은 **그룹당 1문서**다 — steps를 내장하고 그룹 id로 upsert한다. 패스는
step 하나가 끝날 때마다 문서 전체를 다시 저장해 mid-loop 실패(스토리지 503)뒤
재호출이 끝난 step부터 이어가게 한다. 클록 해상도는 Slice 0과 같은 BSON ms
절단이다(실몽고 왕복 동등성 — 검증 B1 선례).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Callable, Protocol
from uuid import uuid4

from services.application.app.analysis.identity_groups import truncate_to_ms


class GroupApprovalStepStatus(StrEnum):
    """계획 Slice 5가 명시한 다섯 값 그대로."""

    PENDING = "pending"
    APPLIED = "applied"
    CONFLICT = "conflict"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class GroupApprovalStep:
    """한 멤버의 처리 결과. ``action`` 은 memory 효과(create·update·add_evidence·
    no_change·conflict)이고, seed 승격은 ``create`` 다(skipped/failed는 None)."""

    candidate_id: str
    status: GroupApprovalStepStatus
    action: str | None
    memory_id: str | None
    version: int | None
    error: str | None


@dataclass(frozen=True, slots=True)
class CandidateIdentityGroupApproval:
    group_id: str
    project_id: str
    expected_revision: int
    canonical_memory_id: str | None
    steps: tuple[GroupApprovalStep, ...]
    created_at: datetime | None
    updated_at: datetime | None


class GroupApprovalJobStatus(StrEnum):
    """그룹 승인 잡의 수명(비동기 잡 브리프 2026-12-04 D1=A·D2=A).

    step 상태(위 다섯 값)와 따로 둔다 — 잡은 "패스가 돌았는가"이고 step은 "멤버가
    어디까지 반영됐는가"다. 자동 재시도(D3-B)를 나중에 열어도 step 리터럴은 무변이다.
    """

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"


_ACTIVE_JOB_STATUSES = (GroupApprovalJobStatus.QUEUED, GroupApprovalJobStatus.RUNNING)


@dataclass(frozen=True, slots=True)
class GroupApprovalJobResult:
    """끝난 패스의 관측 스냅샷. 무변경 패스는 진행 문서를 쓰지 않으므로(Slice 5)
    결과를 잡 문서에 따로 남겨야 조회가 그 패스의 steps 를 보여 줄 수 있다."""

    expected_revision: int
    canonical_memory_id: str | None
    steps: tuple[GroupApprovalStep, ...]
    changed: int


@dataclass(frozen=True, slots=True)
class GroupApprovalJob:
    """그룹당 1문서(``group_id`` 가 키 — D2=A). 재접수는 같은 문서를 덮는다.

    ``request_id`` 는 접수마다 새로 만든다 — 워커 정산의 dedupe 키다(같은 잡의
    lease 재차지는 같은 키라 원장 한 행, 사람이 다시 누른 재개는 새 키).
    ``error`` 는 패스가 아예 돌지 못한 사유다(``revision_mismatch``·``not_found``·
    ``judge_not_configured``·``storage_unavailable``·``internal_error``). 멤버
    국소 실패(판정 실패)는 여기가 아니라 step 의 ``failed`` 다.
    """

    group_id: str
    project_id: str
    request_id: str
    expected_revision: int
    requested_by: str | None
    status: GroupApprovalJobStatus
    queued_at: datetime
    claimed_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    error_detail: str | None = None
    result: GroupApprovalJobResult | None = None


class CandidateIdentityGroupApprovalRepository(Protocol):
    """승인 진행의 저장 계약. 문서의 정체성은 (project, group)이다.

    잡(2026-12-04)은 진행 문서와 **다른 문서**다 — 잡만 있는 그룹을 "진행이
    저장된 그룹"으로 읽으면 승인 패스의 재구성 분기(reconcile)가 달라진다.
    """

    def save(
        self, approval: CandidateIdentityGroupApproval
    ) -> None: ...

    def get(
        self, project_id: str, group_id: str
    ) -> CandidateIdentityGroupApproval | None: ...

    def enqueue_job(self, job: GroupApprovalJob) -> GroupApprovalJob:
        """활성(queued·running) 잡이 없을 때만 ``job`` 을 저장한다. 반환값은 저장된
        잡이거나 이미 활성인 잡이다(이중 접수 없음)."""

    def get_job(
        self, project_id: str, group_id: str
    ) -> GroupApprovalJob | None: ...

    def claim_next_job(
        self, *, now: datetime, stale_before: datetime
    ) -> GroupApprovalJob | None:
        """가장 먼저 접수된 queued 잡, 또는 lease 가 만료된 running 잡을 원자적으로
        running 으로 옮겨 돌려준다."""

    def finish_job(self, job: GroupApprovalJob) -> bool:
        """``job.claimed_at`` 이 저장된 값과 같을 때만 쓴다 — lease 를 빼앗긴 워커가
        새 주인의 상태를 덮지 않게 한다."""

    def purge_project(self, project_id: str) -> None: ...


class InMemoryCandidateIdentityGroupApprovalRepository:
    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], CandidateIdentityGroupApproval] = {}
        self._jobs: dict[str, GroupApprovalJob] = {}

    def save(self, approval: CandidateIdentityGroupApproval) -> None:
        self._docs[(approval.project_id, approval.group_id)] = approval

    def get(
        self, project_id: str, group_id: str
    ) -> CandidateIdentityGroupApproval | None:
        return self._docs.get((project_id, group_id))

    def enqueue_job(self, job: GroupApprovalJob) -> GroupApprovalJob:
        existing = self._jobs.get(job.group_id)
        if existing is not None and existing.status in _ACTIVE_JOB_STATUSES:
            return existing
        self._jobs[job.group_id] = job
        return job

    def get_job(
        self, project_id: str, group_id: str
    ) -> GroupApprovalJob | None:
        job = self._jobs.get(group_id)
        return job if job is not None and job.project_id == project_id else None

    def claim_next_job(
        self, *, now: datetime, stale_before: datetime
    ) -> GroupApprovalJob | None:
        claimable = [
            job for job in self._jobs.values()
            if job.status is GroupApprovalJobStatus.QUEUED
            or (
                job.status is GroupApprovalJobStatus.RUNNING
                and job.claimed_at is not None
                and job.claimed_at <= stale_before
            )
        ]
        if not claimable:
            return None
        job = min(claimable, key=lambda item: (item.queued_at, item.group_id))
        claimed = replace(
            job, status=GroupApprovalJobStatus.RUNNING, claimed_at=now
        )
        self._jobs[job.group_id] = claimed
        return claimed

    def finish_job(self, job: GroupApprovalJob) -> bool:
        current = self._jobs.get(job.group_id)
        if (
            current is None
            or current.status is not GroupApprovalJobStatus.RUNNING
            or current.claimed_at != job.claimed_at
        ):
            return False
        self._jobs[job.group_id] = job
        return True

    def purge_project(self, project_id: str) -> None:
        self._docs = {
            key: doc
            for key, doc in self._docs.items()
            if key[0] != project_id
        }
        self._jobs = {
            key: job
            for key, job in self._jobs.items()
            if job.project_id != project_id
        }


class CandidateIdentityGroupApprovalService:
    """진행 문서의 public service — 문서 시각(stamp)의 정본도 이곳이다.

    ``save`` 는 문서 시각을 찍고 저장된 문서를 돌려준다(``created_at`` 은 첫
    저장의 값이 재저장에서 보존된다). 오케스트레이션은 항상 반환값을 다음
    읽기의 정본으로 삼는다.
    """

    def __init__(
        self,
        repository: CandidateIdentityGroupApprovalRepository,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repository
        raw_clock = clock or (lambda: datetime.now(UTC))
        self._clock = lambda: truncate_to_ms(raw_clock())

    def save(
        self, approval: CandidateIdentityGroupApproval
    ) -> CandidateIdentityGroupApproval:
        existing = self._repo.get(approval.project_id, approval.group_id)
        now = self._clock()
        stored = replace(
            approval,
            created_at=(
                existing.created_at
                if existing is not None and existing.created_at is not None
                else (approval.created_at if approval.created_at is not None
                      else now)
            ),
            updated_at=now,
        )
        self._repo.save(stored)
        return stored

    def get(
        self, project_id: str, group_id: str
    ) -> CandidateIdentityGroupApproval | None:
        return self._repo.get(project_id, group_id)

    # --- 비동기 잡(2026-12-04 브리프 D1=A·D2=A) ---------------------------------

    def enqueue_job(
        self, *, project_id: str, group_id: str, expected_revision: int,
        requested_by: str | None,
    ) -> GroupApprovalJob:
        return self._repo.enqueue_job(
            GroupApprovalJob(
                group_id=group_id, project_id=project_id,
                request_id=f"gaj:{uuid4().hex}",
                expected_revision=expected_revision,
                requested_by=requested_by,
                status=GroupApprovalJobStatus.QUEUED,
                queued_at=self._clock(),
            )
        )

    def get_job(
        self, project_id: str, group_id: str
    ) -> GroupApprovalJob | None:
        return self._repo.get_job(project_id, group_id)

    def claim_next_job(
        self, *, claim_timeout_seconds: float
    ) -> GroupApprovalJob | None:
        now = self._clock()
        return self._repo.claim_next_job(
            now=now, stale_before=now - timedelta(seconds=claim_timeout_seconds)
        )

    def finish_job(
        self, job: GroupApprovalJob, *, result: GroupApprovalJobResult | None,
        error: str | None = None, error_detail: str | None = None,
    ) -> GroupApprovalJob:
        finished = replace(
            job, status=GroupApprovalJobStatus.DONE,
            finished_at=self._clock(), result=result,
            error=error, error_detail=error_detail,
        )
        self._repo.finish_job(finished)
        return finished

    def purge_project(self, project_id: str) -> None:
        # project 파기의 승인 진행 다리 — execute_project_purge 가 호출한다.
        # 잡 문서도 같은 project 자식이라 같은 호출이 지운다.
        self._repo.purge_project(project_id)
