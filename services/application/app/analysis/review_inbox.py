"""Read-only Phase 6 review inbox over candidates and open conflicts."""

from dataclasses import dataclass
from typing import Any, Mapping

from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroup, CandidateIdentityGroupService, CandidateIdentityRelation,
    IdentityGroupStatus, IdentityRelationVerdict,
)
from services.application.app.analysis.models import (
    AnalysisCandidate, AnalysisCandidateType,
)
from services.application.app.analysis.review_queue import (
    ReviewQueueEntry, ReviewQueueService,
)
from services.application.app.analysis.service import AnalysisService
from services.application.app.memory.models import MemoryEntry
from services.application.app.memory.service import MemoryService

#: identity_rationale_summary 상한. 활동 로그 "짧은 값"(`ACTIVITY_VALUE_MAX_CHARS`)·
#: 장면 메모 목록 미리보기(`SCENE_NOTE_PREVIEW_MAX_CHARS`)와 같은 값이다 — 목록에
#: 싣는 텍스트 조각에 두 번째 숫자를 만들지 않는다(notes.py 선례).
IDENTITY_RATIONALE_SUMMARY_MAX_CHARS = 200


@dataclass(frozen=True, slots=True)
class FieldDiff:
    field: str
    before: Any
    after: Any


@dataclass(frozen=True, slots=True)
class ConflictDetail:
    entry: ReviewQueueEntry
    matched_memory: MemoryEntry | None
    diff: tuple[FieldDiff, ...]


@dataclass(frozen=True, slots=True)
class IdentityGroupSummary:
    """목록 렌더에 필요한 identity group 최소값(정체성 그룹 Slice 3).

    소속의 정본은 **open(non-closed) 그룹과 member 행**이다 — relation 행의
    ``group_id``는 기록 시점 값이라 병합으로 흡수된(``closed``) 그룹을 가리킬
    수 있으므로 표시 전용이다. ``member_ids``는 그 멤버십을 검토함 population
    (needs_review·미승격)으로 자른 roster다 — 검토함을 떠난 stale member는
    목록 렌더에 싣지 않는다(member 수명 자체는 Slice 4·5가 확정한다).

    ``revision``만 표시 전용이 아니라 **요청 입력**이다(Slice 6 브리프 D1=A,
    2026-09-06): 그룹 승인 body의 ``expected_revision``이 필수인데 읽기면이
    값을 주지 않아 UI가 승인 버튼을 만들 수 없었다. 값은 살아 있는 그룹의
    것을 그대로 싣는다 — 파생하지 않는다(``set_group_status``에서만 오른다).
    """

    group_id: str
    status: IdentityGroupStatus
    revision: int
    member_ids: tuple[str, ...]
    rationale_summary: str | None


@dataclass(frozen=True, slots=True)
class ReviewInboxItem:
    candidate: AnalysisCandidate
    conflicts: tuple[ConflictDetail, ...]
    #: 정체성 그룹 Slice 3 — additive 읽기면 메타데이터. ungrouped는 None.
    identity_group: IdentityGroupSummary | None = None


class ReviewInboxNotFound(LookupError):
    pass


class ReviewInboxService:
    def __init__(self, *, analysis_service: AnalysisService,
                 memory_service: MemoryService,
                 review_queue: ReviewQueueService,
                 identity_groups: CandidateIdentityGroupService) -> None:
        self._analysis = analysis_service
        self._memory = memory_service
        self._queue = review_queue
        self._identity = identity_groups

    def _visible_candidates(
        self, project_id: str
    ) -> tuple[AnalysisCandidate, ...]:
        """검토함 population: needs_review 이고 승격되지 않은 후보. 승격 여부는
        한 번에 묻는다 — 후보마다 물으면 검토함 크기만큼 왕복한다(v1.9.8)."""
        candidates = self._analysis.list_needs_review_candidates(
            project_id=project_id
        )
        promoted = self._memory.promoted_candidate_ids(
            project_id, tuple(candidate.id for candidate in candidates)
        )
        return tuple(
            candidate for candidate in candidates if candidate.id not in promoted
        )

    def list_items(self, *, project_id: str) -> tuple[ReviewInboxItem, ...]:
        candidates = self._visible_candidates(project_id)
        open_by_candidate: dict[str, list[ReviewQueueEntry]] = {}
        for entry in self._queue.list_open(project_id):
            open_by_candidate.setdefault(entry.candidate_id, []).append(entry)
        identity_groups = self._identity_summaries(project_id, candidates)
        memories = self._matched_memories(
            project_id,
            (entry for entries in open_by_candidate.values() for entry in entries),
        )
        return tuple(
            self._item(
                candidate,
                open_by_candidate.get(candidate.id, []),
                identity_group=identity_groups.get(candidate.id),
                memories=memories,
            )
            for candidate in candidates
        )

    def _matched_memories(
        self, project_id: str, entries
    ) -> dict[str, MemoryEntry]:
        """충돌 항목이 가리키는 정본을 한 번에 — 항목마다 읽지 않는다(v1.9.8)."""
        memory_ids = tuple(sorted({
            entry.matched_memory_id for entry in entries
            if entry.matched_memory_id is not None
        }))
        if not memory_ids:
            return {}
        return self._memory.memories_by_id(
            project_id=project_id, memory_ids=memory_ids
        )

    def get_item(self, *, project_id: str, candidate_id: str) -> ReviewInboxItem:
        # 목록과 같은 population·그룹 요약을 쓰되, 충돌 상세(정본 조회)는 이
        # 후보 것만 만든다 — 종전에는 목록 전체를 만든 뒤 하나를 골랐다.
        candidates = self._visible_candidates(project_id)
        candidate = next(
            (value for value in candidates if value.id == candidate_id), None
        )
        if candidate is None:
            raise ReviewInboxNotFound("review inbox candidate not found")
        entries = [
            entry for entry in self._queue.list_open(project_id)
            if entry.candidate_id == candidate_id
        ]
        return self._item(
            candidate, entries,
            identity_group=self._identity_summaries(
                project_id, candidates
            ).get(candidate_id),
            memories=self._matched_memories(project_id, entries),
        )

    def _identity_summaries(
        self, project_id: str, candidates: tuple[AnalysisCandidate, ...]
    ) -> dict[str, IdentityGroupSummary]:
        """후보별 identity group 요약. 계산은 목록 단위로 한 번만 돈다."""
        visible = {candidate.id for candidate in candidates}
        if not visible:
            return {}
        # A group name correction mints pending successors. Relations remain
        # historical judgements about their original candidate IDs; follow the
        # version chain for display without rewriting those judgements.
        ancestor_to_visible: dict[str, str] = {}
        for candidate in candidates:
            current = candidate
            ancestor_to_visible[current.id] = candidate.id
            while current.supersedes_candidate_id is not None:
                current = self._analysis.get_candidate(
                    project_id=project_id,
                    candidate_id=current.supersedes_candidate_id,
                )
                ancestor_to_visible[current.id] = candidate.id
        relations = self._identity.list_relations(project_id)
        # 병합 생존 규칙과 같은 순서(오래된 그룹 first) — 후보가 non-closed
        # 그룹에 동시에 들어 있는 비정상 상태에서도 결정적으로 말한다.
        groups = sorted(
            (
                group for group in self._identity.list_groups(project_id)
                if group.status is not IdentityGroupStatus.CLOSED
            ),
            key=lambda group: (group.created_at, group.group_id),
        )
        # 멤버는 프로젝트 단위로 한 번에 읽는다 — 그룹마다 읽으면 그룹 수의
        # 두 배만큼 왕복한다(v1.9.8).
        visible_members: dict[str, list[str]] = {}
        for member in self._identity.list_project_members(project_id):
            if member.candidate_id in visible:
                visible_members.setdefault(member.group_id, []).append(
                    member.candidate_id
                )
        rosters: dict[str, tuple[str, ...]] = {}
        groups_of: dict[str, list[CandidateIdentityGroup]] = {}
        for group in groups:
            roster = tuple(sorted(visible_members.get(group.group_id, ())))
            if len(roster) < 2:
                # 검토함에서 가시 멤버가 하나뿐인 그룹은 묶을 것이 없다.
                continue
            rosters[group.group_id] = roster
            for candidate_id in roster:
                groups_of.setdefault(candidate_id, []).append(group)
        # relation 을 한 번만 돈다 — 종전에는 그룹마다 전체 relation 을 다시
        # 돌아 그룹 수 × relation 수였다. 판단 규칙은 그대로다: 같은 타입,
        # SAME, 두 끝이 모두 그 그룹의 현재 roster.
        latest_same: dict[str, dict[str, CandidateIdentityRelation]] = {}
        for relation in relations:
            if relation.verdict is not IdentityRelationVerdict.SAME:
                continue
            left = ancestor_to_visible.get(relation.left_candidate_id)
            right = ancestor_to_visible.get(relation.right_candidate_id)
            if left is None or right is None or left == right:
                continue
            for group in groups_of.get(left, ()):
                if relation.candidate_type is not group.candidate_type:
                    continue
                if right not in rosters[group.group_id]:
                    continue
                # relation.group_id는 보지 않는다(기록 시점 값 — 표시 전용).
                # 소속·근거 선택의 정본은 현재 roster의 pair 멤버십이다.
                order = (relation.created_at, relation.left_candidate_id,
                         relation.right_candidate_id)
                per_group = latest_same.setdefault(group.group_id, {})
                for candidate_id in (left, right):
                    current = per_group.get(candidate_id)
                    if current is None or order > (
                        current.created_at, current.left_candidate_id,
                        current.right_candidate_id,
                    ):
                        per_group[candidate_id] = relation
        summaries: dict[str, IdentityGroupSummary] = {}
        for group in groups:
            roster = rosters.get(group.group_id)
            if roster is None:
                continue
            group_latest = latest_same.get(group.group_id, {})
            for candidate_id in roster:
                if candidate_id in summaries:
                    continue
                rationale = group_latest.get(candidate_id)
                summaries[candidate_id] = IdentityGroupSummary(
                    group_id=group.group_id,
                    status=group.status,
                    revision=group.revision,
                    member_ids=roster,
                    rationale_summary=(
                        rationale.rationale[:IDENTITY_RATIONALE_SUMMARY_MAX_CHARS]
                        if rationale is not None else None
                    ),
                )
        return summaries

    def _item(self, candidate: AnalysisCandidate,
              entries: list[ReviewQueueEntry],
              *, identity_group: IdentityGroupSummary | None,
              memories: Mapping[str, MemoryEntry]) -> ReviewInboxItem:
        conflicts = tuple(
            self._conflict(candidate.payload, entry, memories)
            for entry in sorted(entries, key=lambda value: value.id)
        )
        return ReviewInboxItem(
            candidate=candidate, conflicts=conflicts,
            identity_group=identity_group,
        )

    def _conflict(self, candidate_payload: Mapping[str, Any],
                  entry: ReviewQueueEntry,
                  memories: Mapping[str, MemoryEntry]) -> ConflictDetail:
        # 없거나 다른 프로젝트의 정본은 memories 에 없다 — 종전 MemoryNotFound → None.
        memory = (
            memories.get(entry.matched_memory_id)
            if entry.matched_memory_id is not None else None
        )
        diff = _payload_diff(memory.payload, candidate_payload) if memory else ()
        return ConflictDetail(entry=entry, matched_memory=memory, diff=diff)


def _payload_diff(before: Mapping[str, Any], after: Mapping[str, Any]) -> tuple[FieldDiff, ...]:
    return tuple(
        FieldDiff(field=field, before=before.get(field), after=after.get(field))
        for field in sorted(set(before) | set(after))
        if before.get(field) != after.get(field)
    )


@dataclass(frozen=True, slots=True)
class ActionAffordance:
    """Declares whether a review action is available on an inbox item, and when
    not, why (v1.6.67) — so a frontend can render disabled controls with a
    tooltip. Eligibility is recomputed at read time from item state; the write
    endpoints remain the authority (an eligible=True affordance does not skip the
    write's own validation). See docs/plans/06-review-inbox-affordances-decisions.md."""

    action: str
    eligible: bool
    reason: str | None = None


_CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION


def candidate_affordances() -> tuple[ActionAffordance, ...]:
    """The inbox only surfaces needs_review, non-promoted candidates, so all
    three candidate review actions are always available (v1.6.61/66)."""
    return (
        ActionAffordance("confirm", True),
        ActionAffordance("reject", True),
        ActionAffordance("edit", True),
    )


def conflict_affordances(conflict: ConflictDetail) -> tuple[ActionAffordance, ...]:
    """merge/split reconciliation is character-only; merge additionally needs a
    resolvable matched canonical (``reconciliation.py`` reconcile guard)."""
    is_character = conflict.entry.candidate_type is _CHARACTER
    has_matched = conflict.matched_memory is not None
    if not is_character:
        merge_reason = split_reason = "merge/split is character-only"
    else:
        split_reason = None
        merge_reason = (
            None if has_matched
            else "merge requires a matched canonical memory"
        )
    return (
        ActionAffordance("merge", is_character and has_matched, merge_reason),
        ActionAffordance("split", is_character, split_reason),
    )


def gate_finding_affordances(*, is_open: bool) -> tuple[ActionAffordance, ...]:
    """A gate finding can be resolved/dismissed only while open (v1.6.65)."""
    reason = None if is_open else "gate finding is already terminal"
    return (
        ActionAffordance("resolve", is_open, reason),
        ActionAffordance("dismiss", is_open, reason),
    )
