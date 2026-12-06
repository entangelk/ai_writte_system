"""정체성 그룹 단위 검토 액션(정체성 그룹 Slice 4·5).

그룹 거절(Slice 4, 2026-09-04)은 한 번의 조작이 여러 후보에 적용되는 **배치
검토 판단**이다. 일괄 승격(``candidates_auto_promoted``)과 같은 종류라는 것이
착수 브리프의 전제였고, 그래서 오케스트레이션도 같은 모양이다 — 저장 멤버십을
읽어 개별 거절 경로(``CandidateReviewService.reject``)를 멤버별으로 적용한다.
전이·de-index·대기열 dismissal·멱등은 전부 그 경로의 것이고, 이 서비스는
어떤 후보를 대상으로 삼을지(상태 기계 판정)와 결과의 분류만 소유한다.

그룹 승인(Slice 5, 2026-09-04 — 착수 브리프 D1=A·D2=A·D3=A·D4=A)은 같은
멤버십 위에 **오케스트레이션**을 얹는다: 첫 eligible 멤버를 canonical로
승격하고(개별 confirm 경로 그대로) 나머지를 그 canonical을 **강제 대상**으로
compare judge에 넣어 update/add_evidence/no_change/conflict로 수렴시킨다.
단계별 진행은 ``identity_group_approvals`` 문서에 저장되고 재시도는 applied
step을 재실행하지 않는다.

이 모듈이 확정한 리터럴 — 거절(Slice 4):

* **멤버 판정은 후보 상태 기계만 본다**: needs_review면 거절, 그 외
  (confirmed·rejected·superseded — terminal 전 종류)는 skip한다. 승격
  여부(``is_candidate_promoted``)는 보지 않는다 — 개별 reject와 같은 면이다.
* **closed 그룹은 404** — 병합으로 흡수된 껍데기며, 읽기면의 정본이 open
  그룹과 member 행이기 때문이다(Slice 3). ``contradicted``는 여전히 묶는다.
* **그룹·멤버 행은 바꾸지 않는다** — 멤버십은 append-only 참조이고, 수명은
  후보 상태로 표현된다. 거절된 멤버는 검토함 population 교집합(Slice 3
  roster)에서 자연히 사라진다. ``member_status`` 신규 값은 만들지 않는다.
* **부분 실패는 멤버 상태 멱등으로 치유된다** — 각 멤버 쓰기는 독립적·멱등이라
  중간 실패(스토리지 503) 뒤 재호출이 이미 끝난 멤버를 skip하며 이어간다.
  (승인 경로의 같은 축은 step 문서 저장이 잡는다 — 아래.)

승인(Slice 5):

* **D1=A — revision이 멱등 key를 겸한다**: 요청 ``expected_revision`` ≠ 그룹
  현재 revision이면 409. 같은 revision 재전송은 문서의 진행과 붕괴해
  replay/이어가기가 된다.
* **canonical은 그룹이 정한다** — judge 대상 선택을 scope matcher에 맡기지
  않는다(create 폴스루로 두 번째 canonical이 생기는 것이 C안이 막으려던
  것이다). 멤버 중 승격된 memory가 있으면(개별 승격·잃은 패스 재구성 모두)
  **가장 이른 CANONICAL memory를 채택**한다.
* **D2=A — applied 멤버는 confirm의 부수효과 세트로 닫는다**: confirmed 전이
  + de-index + 대기열 resolve. memory write만 갈린다(승격/버전/무변).
  conflict 멤버는 needs_review 잔류 + 검토 대기열 적재(적용 경로와 같은 모양).
* **D4=A — 첫 판정 실패에 step=failed·패스 종료**(나머지는 pending 잔류,
  재호출이 이어간다). 응답은 step 상태를 싣는다 — 부분 실패는 성공처럼
  닫지 않는다(Slice 6 전제).
* **그룹·멤버·relation 행은 승인도 바꾸지 않는다**(D3=A — 거절과 대칭).
* **떡밥의 답은 정본에 남는다**(SoT v1.9.6, 2026-12-05): 추출 프롬프트 v10 이
  회수(답을 가진 떡밥 후보)를 원래 떡밥과 한 그룹으로 잇는다. 그 그룹을 승인할
  때 — 답 없는 canonical 에 답을 가진 멤버가 오면 판정 없이 ``update``(답이
  정본에 올라간다), 답 있는 canonical 을 답 없는 멤버가 ``update`` 하려 하면
  ``add_evidence`` 로 낮춘다(답을 지우지 않는다). 그 밖은 judge 판정 그대로.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from services.application.app.analysis.candidate_review import (
    CandidateReviewService,
)
from services.application.app.analysis.compare import (
    AnalysisCompareService,
    CompareAction,
    CompareJudgeNotConfigured,
    InvalidJudgeResult,
)
from services.application.app.analysis.identity_group_approvals import (
    CandidateIdentityGroupApproval,
    CandidateIdentityGroupApprovalService,
    GroupApprovalJob,
    GroupApprovalStep,
    GroupApprovalStepStatus,
)
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupNotFoundError,
    CandidateIdentityGroupRevisionMismatch,
    CandidateIdentityGroupService,
    IdentityGroupStatus,
)
from services.application.app.analysis.identity_judging import (
    CandidateIdentityJudgingService,
)
from services.application.app.analysis.models import (
    AnalysisCandidateStatus, AnalysisCandidateType,
)
from services.application.app.analysis.review_queue import ReviewQueueService
from services.application.app.analysis.service import AnalysisService
from services.application.app.memory.models import MemoryEntry, MemoryStatus
from services.application.app.memory.service import MemoryService
from services.llm_gateway.app.errors import ProviderError


@dataclass(frozen=True, slots=True)
class _ApprovalPlan:
    """``_plan_approval`` 의 산출 — 승인 패스가 이어 받는 상태 그대로."""

    group: Any
    members: Any
    stored: CandidateIdentityGroupApproval | None
    steps: dict[str, GroupApprovalStep]
    canonical: MemoryEntry | None
    changed: int
    runnable: list[str]


@dataclass(frozen=True, slots=True)
class GroupRejectResult:
    """``rejected``/``skipped`` 는 이번 호출이 분류한 멤버 후보 id(정렬)."""

    group_id: str
    rejected: tuple[str, ...]
    skipped: tuple[str, ...]

    @property
    def idempotent_replay(self) -> bool:
        # CandidateReviewResult.idempotent_replay = not transition.changed 의
        # 그룹판 — 하나도 바꾸지 않은 호출은 replay다.
        return not self.rejected


@dataclass(frozen=True, slots=True)
class GroupApproveResult:
    """승인 패스의 관측. ``steps`` 는 후보 id 정렬(거절과 같은 결정성 리터럴).

    ``changed`` 는 이번 패스에 applied|conflict로 옮은 step 수 — 활동 로그의
    "변경≥1"과 idempotent_replay의 정본이다.
    """

    group_id: str
    expected_revision: int
    canonical_memory_id: str | None
    steps: tuple[GroupApprovalStep, ...]
    changed: int

    @property
    def idempotent_replay(self) -> bool:
        return self.changed == 0

    @property
    def applied_count(self) -> int:
        return sum(
            1 for s in self.steps if s.status is GroupApprovalStepStatus.APPLIED
        )

    @property
    def conflict_count(self) -> int:
        return sum(
            1 for s in self.steps if s.status is GroupApprovalStepStatus.CONFLICT
        )

    @property
    def skipped_count(self) -> int:
        return sum(
            1 for s in self.steps if s.status is GroupApprovalStepStatus.SKIPPED
        )


class GroupApprovalRemovalOutbox(Protocol):
    """개별 confirm 경로와 같은 de-index seam(candidate_review 의 거울)."""

    def enqueue_candidate_removed(
        self, *, project_id: str, candidate_id: str
    ) -> object: ...

    def enqueue_candidate_upserted(
        self, *, project_id: str, candidate_id: str
    ) -> object: ...


class GroupNameCorrectionInvalid(ValueError):
    pass


class GroupNameCorrectionConflict(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class HomonymTagResult:
    """``candidate_id`` 는 태그가 붙은 새 버전, ``group_id`` 는 그 버전이 이름 키로
    들어간 그룹(혼자면 ``None``)."""

    original_candidate_id: str
    candidate_id: str
    group_id: str | None
    idempotent_replay: bool


@dataclass(frozen=True, slots=True)
class GroupNameCorrectionResult:
    group_id: str
    group_revision: int
    corrected_ids: tuple[str, ...]
    #: 고친 후보들이 이제 속한 그룹이 ``group_id`` 와 다를 때 그 그룹 — 같은 이름의
    #: 더 오래된 그룹에 흡수됐다는 뜻이다. 이 그룹이 살아남아 다른 그룹을 흡수했거나
    #: 합칠 그룹이 없었으면 ``None``(후보는 ``group_id`` 에 그대로 있다).
    merged_group_id: str | None = None


class CandidateIdentityGroupReviewService:
    def __init__(
        self,
        *,
        identity_groups: CandidateIdentityGroupService,
        candidate_review: CandidateReviewService,
        analysis_service: AnalysisService,
        approvals: CandidateIdentityGroupApprovalService,
        compare: AnalysisCompareService,
        memory_service: MemoryService,
        review_queue: ReviewQueueService,
        removal_outbox: GroupApprovalRemovalOutbox | None = None,
    ) -> None:
        self._identity = identity_groups
        self._candidate_review = candidate_review
        self._analysis = analysis_service
        # Slice 5(그룹 승인) 조립 — 단계별 진행 저장·판정 seam·버전 upsert·
        # confirm 부수효과(de-index·대기열). 거절 경로는 이들을 쓰지 않는다.
        self._approvals = approvals
        self._compare = compare
        self._memory = memory_service
        self._review_queue = review_queue
        self._removal_outbox = removal_outbox
        # 동명이인 태그 뒤 다시 묶기. 인물은 판정 없이 이름 키로 묶이므로 judge 가
        # 필요 없다(브리프 D1=A) — 게이트웨이 없는 배포에서도 태그가 동작한다.
        self._same_name = CandidateIdentityJudgingService(
            group_service=identity_groups,
            candidate_repository=analysis_service.repository,
        )

    async def tag_homonym(
        self, *, project_id: str, candidate_id: str, homonym_tag: str,
    ) -> HomonymTagResult:
        """검토 대기 인물 후보 하나에 동명이인 태그를 붙인다(브리프 D2=C1).

        새 버전은 이름 키가 달라지므로 옛 그룹을 떠나 새 키의 그룹에 든다. 옛 후보는
        ``superseded`` 라 옛 그룹의 가시 멤버에서 자연히 빠지고(멤버 행은
        append-only 그대로), 옛 그룹은 revision 을 올려 낡은 승인 요청을 막는다.
        재시도는 replay 다 — 중간에 끊긴 부수효과(색인·대기열·묶기)는 멱등하게 다시
        한다(이름 교정의 복구와 같은 모양)."""
        old_groups = [
            group for group in self._identity.groups_by_ids(
                project_id, tuple(
                    member.group_id for member in self._identity.members_for_candidates(
                        project_id, (candidate_id,)
                    )
                ),
            )
            if group.status is not IdentityGroupStatus.CLOSED
        ]
        edit = self._analysis.tag_pending_homonym(
            project_id=project_id, candidate_id=candidate_id,
            homonym_tag=homonym_tag,
        )
        successor = edit.candidate
        if self._removal_outbox is not None:
            self._removal_outbox.enqueue_candidate_removed(
                project_id=project_id, candidate_id=candidate_id
            )
            self._removal_outbox.enqueue_candidate_upserted(
                project_id=project_id, candidate_id=successor.id
            )
        self._review_queue.resolve_for_candidate(
            project_id=project_id, candidate_id=candidate_id
        )
        if not edit.idempotent_replay:
            for group in old_groups:
                self._identity.bump_revision(project_id, group.group_id)
        group_id = None
        if successor.status is AnalysisCandidateStatus.NEEDS_REVIEW:
            group_id = (await self._same_name.judge_candidate(
                project_id=project_id, candidate_id=successor.id,
            )).group_id
        return HomonymTagResult(
            original_candidate_id=candidate_id, candidate_id=successor.id,
            group_id=group_id, idempotent_replay=edit.idempotent_replay,
        )

    async def correct_group_name(
        self, *, project_id: str, group_id: str, expected_revision: int,
        name: str,
    ) -> GroupNameCorrectionResult:
        """Correct all pending character names while retaining group review.

        같은 이름 = 같은 인물(SoT v1.9.11)이므로, 고친 이름의 그룹이 이미 있으면 둘을
        합친다(2026-12-06 코퍼스: 추출기가 앞 회차에서 이름 대신 호칭을 써 같은 인물이
        두 그룹이 됐다). 합치는 규칙은 판정 서비스의 그룹 병합 그대로다 — 오래된
        그룹이 살아남고 다른 쪽은 ``closed`` 가 된다."""
        group = self._identity.get_group(project_id, group_id)
        if group.status is IdentityGroupStatus.CLOSED:
            raise CandidateIdentityGroupNotFoundError(
                "candidate identity group is closed"
            )
        if expected_revision != group.revision:
            raise CandidateIdentityGroupRevisionMismatch(
                expected=expected_revision, current=group.revision
            )
        if group.candidate_type is not AnalysisCandidateType.CHARACTER_OBSERVATION:
            raise GroupNameCorrectionInvalid("only character groups have a shared name")
        name = name.strip()
        if not name:
            raise GroupNameCorrectionInvalid("name must not be blank")
        approval = self._approvals.get(project_id, group_id)
        if approval is not None and approval.expected_revision == group.revision:
            raise GroupNameCorrectionConflict("group approval has already started")
        candidates = [
            self._analysis.get_candidate(
                project_id=project_id, candidate_id=member.candidate_id
            ) for member in self._identity.list_members(project_id, group_id)
        ]
        if any(candidate.status in (
            AnalysisCandidateStatus.CONFIRMED, AnalysisCandidateStatus.REJECTED
        ) for candidate in candidates):
            raise GroupNameCorrectionConflict("group review has already started")
        # Repair an interrupted pass: a successor may have been stored and its
        # original superseded just before adding the new group member failed.
        member_ids = {candidate.id for candidate in candidates}
        for candidate in tuple(candidates):
            if candidate.status is not AnalysisCandidateStatus.SUPERSEDED:
                continue
            successor = self._analysis.group_name_successor(
                project_id=project_id, candidate_id=candidate.id, group_id=group_id
            )
            if successor is None or successor.status is not AnalysisCandidateStatus.NEEDS_REVIEW:
                continue
            if successor.id not in member_ids:
                self._identity.add_member(
                    project_id=project_id, group_id=group_id,
                    candidate_id=successor.id, candidate_type=group.candidate_type,
                )
                member_ids.add(successor.id)
                candidates.append(successor)
            if self._removal_outbox is not None:
                self._removal_outbox.enqueue_candidate_removed(
                    project_id=project_id, candidate_id=candidate.id
                )
                self._removal_outbox.enqueue_candidate_upserted(
                    project_id=project_id, candidate_id=successor.id
                )
            self._review_queue.resolve_for_candidate(
                project_id=project_id, candidate_id=candidate.id
            )
        pending = [candidate for candidate in candidates
                   if candidate.status is AnalysisCandidateStatus.NEEDS_REVIEW]
        if len(pending) < 2:
            raise GroupNameCorrectionConflict("group needs at least two pending members")
        corrected: list[str] = []
        for candidate in pending:
            if candidate.payload.get("name") == name:
                continue
            edit = self._analysis.correct_pending_name(
                project_id=project_id, candidate_id=candidate.id,
                group_id=group_id, name=name,
            )
            self._identity.add_member(
                project_id=project_id, group_id=group_id,
                candidate_id=edit.candidate.id,
                candidate_type=group.candidate_type,
            )
            if self._removal_outbox is not None:
                self._removal_outbox.enqueue_candidate_removed(
                    project_id=project_id, candidate_id=candidate.id
                )
                self._removal_outbox.enqueue_candidate_upserted(
                    project_id=project_id, candidate_id=edit.candidate.id
                )
            self._review_queue.resolve_for_candidate(
                project_id=project_id, candidate_id=candidate.id
            )
            corrected.append(edit.candidate.id)
        updated = self._identity.bump_revision(project_id, group_id)
        merged_group_id = None
        if corrected:
            survivor = (await self._same_name.judge_candidate(
                project_id=project_id, candidate_id=corrected[0],
            )).group_id
            if survivor is not None and survivor != group_id:
                merged_group_id = survivor
        return GroupNameCorrectionResult(
            group_id=group_id, group_revision=updated.revision,
            corrected_ids=tuple(corrected), merged_group_id=merged_group_id,
        )

    # --- Slice 4 — 그룹 거절 -------------------------------------------------

    def reject_group(self, *, project_id: str, group_id: str) -> GroupRejectResult:
        """그룹의 needs_review 멤버를 전부 거절하고 terminal 멤버는 skip한다.

        멱등은 상태에서 유도한다(요청 key 없음 — 개별 reject와 대칭): 완료된
        그룹의 재호출은 전 멤버가 terminal이므로 skipped 전체·rejected 공백이다.
        """
        group = self._identity.get_group(project_id, group_id)
        if group.status is IdentityGroupStatus.CLOSED:
            # 읽기면이 closed 그룹을 소속 정본에서 빼는 것과 같은 순서다 —
            # 존재하지 않는 검토 대상에 답한다.
            raise CandidateIdentityGroupNotFoundError(
                "candidate identity group is closed"
            )
        rejected: list[str] = []
        skipped: list[str] = []
        for member in self._identity.list_members(project_id, group_id):
            candidate = self._analysis.get_candidate(
                project_id=project_id, candidate_id=member.candidate_id
            )
            if candidate.status is not AnalysisCandidateStatus.NEEDS_REVIEW:
                skipped.append(candidate.id)
                continue
            result = self._candidate_review.reject(
                project_id=project_id, candidate_id=candidate.id
            )
            # 상태 검사를 통과했으므로 changed임이 보장된다 — 그럼에도 결과로
            # 분류하는 것은 changed의 정본을 candidate_review 결과로 두는 방어다
            # (auto_promote 의 ``not result.idempotent_replay`` 와 같은 모양).
            if result.idempotent_replay:
                skipped.append(candidate.id)
            else:
                rejected.append(candidate.id)
        return GroupRejectResult(
            group_id=group_id,
            rejected=tuple(sorted(rejected)),
            skipped=tuple(sorted(skipped)),
        )

    # --- Slice 5 — 그룹 승인 -------------------------------------------------

    def _plan_approval(
        self, *, project_id: str, group_id: str, expected_revision: int
    ) -> "_ApprovalPlan":
        """승인 패스의 읽기 전용 계획 — 저장소에 쓰지 않는다(접수 검사가 재사용)."""
        group = self._identity.get_group(project_id, group_id)
        if group.status is IdentityGroupStatus.CLOSED:
            raise CandidateIdentityGroupNotFoundError(
                "candidate identity group is closed"
            )
        if expected_revision != group.revision:
            raise CandidateIdentityGroupRevisionMismatch(
                expected=expected_revision, current=group.revision
            )
        # list_members 는 (added_at, candidate_id) 정렬 — seed 선택의 결정성 축.
        members = self._identity.list_members(project_id, group_id)

        stored = self._approvals.get(project_id, group_id)
        if stored is not None and stored.expected_revision != group.revision:
            # 낡은 패스(판정이 revision을 올렸다) — 현재 revision의 새 패스.
            stored = None
        steps: dict[str, GroupApprovalStep] = (
            {step.candidate_id: step for step in stored.steps}
            if stored is not None else {}
        )
        for member in members:
            if member.candidate_id not in steps:
                steps[member.candidate_id] = _step(
                    member.candidate_id, GroupApprovalStepStatus.PENDING
                )

        # canonical 확보 — 문서가 기억하면 그것, 아니면 멤버 memory에서 채택.
        # 채택이 terminal 분류보다 먼저다: 되살린 step(applied)은 분류가 다시
        # 건드리지 않고, 채택된 eligible 멤버는 루프의 seed 가지(confirm)로
        # 닫히기 때문이다.
        canonical: MemoryEntry | None = None
        if stored is not None and stored.canonical_memory_id is not None:
            canonical = self._memory.get_memory(
                project_id=project_id,
                memory_id=stored.canonical_memory_id,
            )
        changed = 0
        if canonical is None:
            canonical = self._adopt_member_canonical(
                project_id=project_id, members=members, steps=steps,
                reconcile=stored is not None,
            )
            if canonical is not None and stored is not None:
                # 잃은 패스의 재구성 — 이 멤버의 applied는 이번 패스가 문서에
                # 새기는 것이므로 changed가 잰다(첫 패스의 행은 503으로 못
                # 남겼다). 첫 호출의 채택은 남의 일(개별 승격)을 가로채지
                # 않는다 — step은 분류가 skipped로 두고 changed도 0이다.
                changed = sum(
                    1 for step in steps.values()
                    if step.status is GroupApprovalStepStatus.APPLIED
                )

        # pending/failed 중 후보가 terminal이 된 것은 skipped로 — 멤버 판정은
        # 거절과 같은 면(후보 상태 기계만 본다).
        runnable: list[str] = []
        for member in members:
            step = steps[member.candidate_id]
            if step.status in (
                GroupApprovalStepStatus.APPLIED,
                GroupApprovalStepStatus.CONFLICT,
                GroupApprovalStepStatus.SKIPPED,
            ):
                continue
            candidate = self._analysis.get_candidate(
                project_id=project_id, candidate_id=member.candidate_id
            )
            if candidate.status is not AnalysisCandidateStatus.NEEDS_REVIEW:
                steps[member.candidate_id] = _step(
                    member.candidate_id, GroupApprovalStepStatus.SKIPPED
                )
            else:
                runnable.append(member.candidate_id)

        # judge fail-fast — 판정 없이 닫히는 멤버 하나는 면제다.
        # ★ 면제 조건은 "canonical 이 없다"가 아니라 **seed 가지로 닫히는 멤버가
        # runnable 안에 있다**이다(아래 루프의 분기와 같은 조건). 개별 승격으로
        # canonical 을 가진 채 needs_review 로 남은 멤버가 그 경우인데, 종전 식은
        # canonical 이 있다는 이유만으로 면제를 잃어 **판정이 필요 없는 승인을
        # 503 으로 거부**했다(2026-09-06 독립 검증 B1 — 그 그룹은 judge 를 구성하지
        # 않는 한 영영 승인 불가였다).
        exempt = 1 if (
            canonical is None or canonical.source_candidate_id in runnable
        ) else 0
        to_judge = len(runnable) - exempt
        if to_judge > 0 and not self._compare.has_judge:
            raise CompareJudgeNotConfigured(
                "group approval needs the compare judge but none is configured"
            )
        return _ApprovalPlan(
            group=group, members=members, stored=stored, steps=steps,
            canonical=canonical, changed=changed, runnable=runnable,
        )

    def request_approval(
        self, *, project_id: str, group_id: str, expected_revision: int,
        requested_by: str | None,
    ) -> GroupApprovalJob:
        """그룹 승인을 비동기 잡으로 접수한다(2026-12-04 브리프 D1=A·D2=A).

        LLM 없이 판정되는 거부(404 closed·409 revision·503 judge 미구성)는 접수
        전에 그대로 올린다 — 할 일이 없는 요청을 큐에 넣지 않는다. 판정은 워커가
        ``approve_group`` 으로 다시 계획하므로 여기의 계획은 버린다(읽기 전용).
        이미 활성인 잡이 있으면 그 잡을 돌려준다(이중 접수 없음).
        """
        self._plan_approval(
            project_id=project_id, group_id=group_id,
            expected_revision=expected_revision,
        )
        return self._approvals.enqueue_job(
            project_id=project_id, group_id=group_id,
            expected_revision=expected_revision, requested_by=requested_by,
        )

    def approval_state(
        self, *, project_id: str, group_id: str
    ) -> tuple[GroupApprovalJob | None, CandidateIdentityGroupApproval | None]:
        """조회면(D2=A) — 잡과 진행 문서를 함께 돌려준다(진행 중 step 표시용)."""
        return (
            self._approvals.get_job(project_id, group_id),
            self._approvals.get(project_id, group_id),
        )

    async def approve_group(
        self, *, project_id: str, group_id: str, expected_revision: int
    ) -> GroupApproveResult:
        """첫 eligible 멤버 승격 → 나머지를 그 canonical로 수렴시킨다.

        멱등은 진행 문서가 쥔다(D1=A): 같은 revision 재호출은 applied step을
        건너뛰고 failed/pending만 이어간다. 스토리지 실패는 잡지 않고 흘려
        전역 503로 간다(step마다 저장하므로 재호출이 이어간다).
        """
        plan = self._plan_approval(
            project_id=project_id, group_id=group_id,
            expected_revision=expected_revision,
        )
        group, members, stored = plan.group, plan.members, plan.stored
        steps, canonical = plan.steps, plan.canonical
        changed, runnable = plan.changed, plan.runnable

        def _sorted_steps() -> tuple[GroupApprovalStep, ...]:
            return tuple(
                sorted(steps.values(), key=lambda step: step.candidate_id)
            )

        if not runnable and changed == 0:
            # 할 일이 없는 호출(eligible 0 첫 호출·완료된 승인의 replay) —
            # 문서 쓰기도 없는 무변경 replay다.
            return GroupApproveResult(
                group_id=group_id, expected_revision=group.revision,
                canonical_memory_id=(
                    canonical.id if canonical is not None else None
                ),
                steps=_sorted_steps(), changed=0,
            )

        doc = self._save_doc(
            project_id=project_id, group_id=group_id, revision=group.revision,
            canonical=canonical, steps=steps, previous=stored,
        )
        for member in members:
            candidate_id = member.candidate_id
            if candidate_id not in runnable:
                continue
            candidate = self._analysis.get_candidate(
                project_id=project_id, candidate_id=candidate_id
            )
            if canonical is None or canonical.source_candidate_id == candidate_id:
                # seed — 개별 confirm 경로 그대로. 채택된 canonical의 원천
                # 멤버도 이 가지로 닫는다(승격은 이미 있으니 replay).
                seed_memory = self._confirm_seed(
                    project_id=project_id, candidate=candidate
                )
                canonical = seed_memory
                steps[candidate_id] = GroupApprovalStep(
                    candidate_id=candidate_id,
                    status=GroupApprovalStepStatus.APPLIED,
                    action=CompareAction.CREATE.value,
                    memory_id=seed_memory.id, version=seed_memory.version,
                    error=None,
                )
                changed += 1
                doc = self._save_doc(
                    project_id=project_id, group_id=group_id,
                    revision=group.revision, canonical=canonical,
                    steps=steps, previous=doc,
                )
                continue
            try:
                if _brings_an_answer(candidate, canonical):
                    proposal = None
                else:
                    proposal = await self._compare.judge_against(
                        candidate=candidate, memory=canonical
                    )
            except (ProviderError, InvalidJudgeResult) as exc:
                # D4=A — 그 step=failed·패스 종료. 스토리지 503과 다르게 이건
                # 멤버 국소 실패라 200 응답에 상태로 남는다.
                steps[candidate_id] = GroupApprovalStep(
                    candidate_id=candidate_id,
                    status=GroupApprovalStepStatus.FAILED,
                    action=None, memory_id=None, version=None,
                    error=type(exc).__name__,
                )
                self._save_doc(
                    project_id=project_id, group_id=group_id,
                    revision=group.revision, canonical=canonical,
                    steps=steps, previous=doc,
                )
                break
            action = (
                CompareAction.UPDATE if proposal is None
                else _keep_the_answer(candidate, canonical, proposal.action)
            )
            if action is CompareAction.CONFLICT:
                self._review_queue.enqueue(
                    project_id=project_id, job_id=candidate.job_id,
                    candidate_id=candidate_id,
                    candidate_type=candidate.candidate_type,
                    action=CompareAction.CONFLICT,
                    matched_memory_id=canonical.id,
                    rationale=proposal.rationale,
                )
                steps[candidate_id] = GroupApprovalStep(
                    candidate_id=candidate_id,
                    status=GroupApprovalStepStatus.CONFLICT,
                    action=CompareAction.CONFLICT.value,
                    memory_id=canonical.id, version=canonical.version,
                    error=None,
                )
                changed += 1
            else:
                applied_step = await self._apply_to_canonical(
                    project_id=project_id, candidate=candidate,
                    action=action, canonical=canonical,
                )
                steps[candidate_id] = applied_step
                # 버전 적용 뒤의 최신 canonical — 다음 멤버는 이것을 본다.
                canonical = self._memory.get_memory(
                    project_id=project_id,
                    memory_id=applied_step.memory_id
                    if applied_step.memory_id is not None else canonical.id,
                )
                changed += 1
            doc = self._save_doc(
                project_id=project_id, group_id=group_id,
                revision=group.revision, canonical=canonical,
                steps=steps, previous=doc,
            )
        return GroupApproveResult(
            group_id=group_id,
            expected_revision=group.revision,
            canonical_memory_id=canonical.id if canonical is not None else None,
            steps=_sorted_steps(),
            changed=changed,
        )

    def _confirm_seed(self, *, project_id: str, candidate) -> MemoryEntry:
        result = self._candidate_review.confirm(
            project_id=project_id, candidate_id=candidate.id
        )
        return self._memory.get_memory(
            project_id=project_id, memory_id=result.memory_id
        )

    async def _apply_to_canonical(
        self, *, project_id: str, candidate, action: CompareAction,
        canonical: MemoryEntry,
    ) -> GroupApprovalStep:
        """D2=A — memory write(갈림) + confirm의 부수효과 세트(공통)."""
        versioned = None
        if action is CompareAction.UPDATE:
            versioned = self._memory.record_updated_version(
                project_id=project_id, candidate=candidate,
                target_memory_id=canonical.id,
            )
        elif action is CompareAction.ADD_EVIDENCE:
            versioned = self._memory.record_evidence_version(
                project_id=project_id, candidate=candidate,
                target_memory_id=canonical.id,
            )
        transition = self._analysis.transition_candidate(
            project_id=project_id, candidate_id=candidate.id,
            target=AnalysisCandidateStatus.CONFIRMED,
        )
        if transition.changed:
            if self._removal_outbox is not None:
                self._removal_outbox.enqueue_candidate_removed(
                    project_id=project_id, candidate_id=candidate.id
                )
            self._review_queue.resolve_for_candidate(
                project_id=project_id, candidate_id=candidate.id
            )
        if versioned is not None:
            memory_id, version = versioned.memory.id, versioned.memory.version
        else:  # no_change — write 없음, step은 현재 canonical을 가리킨다.
            memory_id, version = canonical.id, canonical.version
        return GroupApprovalStep(
            candidate_id=candidate.id,
            status=GroupApprovalStepStatus.APPLIED,
            action=action.value,
            memory_id=memory_id, version=version, error=None,
        )

    def _adopt_member_canonical(
        self, *, project_id: str, members, steps: dict[str, GroupApprovalStep],
        reconcile: bool,
    ) -> MemoryEntry | None:
        """멤버 중 가장 이른(added_at 순) CANONICAL memory를 그룹 canonical로 채택.

        두 창을 닫는다 — 개별 승격 뒤 그룹 승인(두 번째 canonical 방지)과,
        문서 저장이 mid-flight로 죽은 패스의 재구성(seed 승격은 durable했다).
        ``reconcile``(문서가 있던 패스)일 때만 채택된 멤버의 pending/failed
        step을 applied/create로 되살린다 — 첫 호출의 채택은 남이 한 개별
        승격이므로 이 호출의 변경으로 세지 않는다.
        """
        for member in members:
            memory = self._memory.memory_for_candidate(
                project_id=project_id, candidate_id=member.candidate_id
            )
            if memory is None or memory.status is not MemoryStatus.CANONICAL:
                # superseded 라면 뒤늦은 멤버의 버전이 현재 canonical이다 —
                # added_at 순회가 그 행에 도달해 잡는다.
                continue
            if reconcile:
                step = steps[member.candidate_id]
                if step.status in (
                    GroupApprovalStepStatus.PENDING,
                    GroupApprovalStepStatus.FAILED,
                ):
                    steps[member.candidate_id] = GroupApprovalStep(
                        candidate_id=member.candidate_id,
                        status=GroupApprovalStepStatus.APPLIED,
                        action=CompareAction.CREATE.value,
                        memory_id=memory.id, version=memory.version,
                        error=None,
                    )
            return memory
        return None

    def _save_doc(
        self, *, project_id: str, group_id: str, revision: int,
        canonical: MemoryEntry | None, steps: dict[str, GroupApprovalStep],
        previous: CandidateIdentityGroupApproval | None,
    ) -> CandidateIdentityGroupApproval:
        return self._approvals.save(
            CandidateIdentityGroupApproval(
                group_id=group_id, project_id=project_id,
                expected_revision=revision,
                canonical_memory_id=canonical.id if canonical else None,
                steps=tuple(
                    sorted(steps.values(), key=lambda step: step.candidate_id)
                ),
                created_at=previous.created_at if previous else None,
                updated_at=previous.updated_at if previous else None,
            )
        )


def _step(
    candidate_id: str, status: GroupApprovalStepStatus
) -> GroupApprovalStep:
    return GroupApprovalStep(
        candidate_id=candidate_id, status=status,
        action=None, memory_id=None, version=None, error=None,
    )


def _is_open_question(candidate) -> bool:
    return candidate.candidate_type is AnalysisCandidateType.OPEN_QUESTION_OBSERVATION


def _brings_an_answer(candidate, canonical: MemoryEntry) -> bool:
    """답을 가진 떡밥 멤버가 답 없는 canonical 로 온다 — 판정할 것이 없다."""
    return (
        _is_open_question(candidate)
        and "answer" in candidate.payload
        and "answer" not in canonical.payload
    )


def _keep_the_answer(
    candidate, canonical: MemoryEntry, action: CompareAction
) -> CompareAction:
    """답 없는 멤버의 ``update`` 가 canonical 의 답을 지우지 않게 낮춘다."""
    if (
        action is CompareAction.UPDATE
        and _is_open_question(candidate)
        and "answer" in canonical.payload
        and "answer" not in candidate.payload
    ):
        return CompareAction.ADD_EVIDENCE
    return action
