"""미승인 후보 정체성 그룹 Slice 1 — shortlist와 판정 서비스.

계획: ``docs/plans/pending-candidate-identity-grouping-implementation-phases.md``
Slice 1(오너 C 채택, 2026-09-02). 후보 하나를 기준으로 같은 project/type의
``needs_review`` 후보를 shortlist하고, 주입된 identity judge seam으로
``same|different|uncertain`` relation을 저장한다. **runner·HTTP 배선은 이 Slice
밖이다**(Slice 2). 저장은 Slice 0 의 public service
(``CandidateIdentityGroupService``)만 사용한다 — 컬렉션을 직접 읽지 않는다.

이 Slice가 확정하는 계약 리터럴:

- **판정 재사용**(Slice 0 이 이 Slice로 넘긴 정책): pair에 저장된 relation이
  있으면 judge를 다시 부르지 않고 그 판정을 재사용한다. 첫 판정이 승리하되
  재실행의 효과 적용(그룹 연결·모순 표시)은 멱등하게 다시 일어난다 — 중간에
  죽은 실행이 남긴 빈자리를 스스로 메운다.
- **인물은 판정하지 않는다**(동명이인 브리프 D1=A, 2026-12-06): 이름 키
  (``memory/scope.character_key`` — 정규화 이름 + 동명이인 태그)가 같으면 같은
  인물이다. 판정 호출·예산·모순 표시 없이 묶고 relation 은 ``same_name`` 이다.
  아래의 판정·예산·모순 규칙은 사건의 것이다.
- **떡밥은 판정하지 않는다**(판정 비용 브리프 B, 2026-12-06): shortlist 가 늘
  비어 no-op 이다. 떡밥 그룹은 추출기의 회수 연결(``link_resolution``)로만 생긴다.
- **shortlist**: character는 이름 키 일치 신호가 전부다
  (후보 payload에는 별칭 필드가 없다 — 2B.7 alias matcher는 canonical 축이라 이
  경로에 쓰지 않는다). event/open-question은 주입된 retriever가 고르고,
  **retriever가 없으면 shortlist가 비는 no-op**다(fail-closed 아님).
- **judge 미구성**: 판정이 필요한 pair가 있을 때 명시 오류. shortlist가 비면
  judge 없이도 no-op로 끝난다.
- **``same``만 group member로 연결**되고 ``uncertain``은 relation만 남긴다.
  새 ``different`` relation이 기존 ``same`` 연결 성분과 충돌하면 relation은
  보존하고 group ``status``를 ``contradicted``로 올린다. 모순 감지는 **도착
  순서와 무관**하다 — ``same``이 기존 ``different``와 충돌하는 삼각형을 닫아도
  같은 표시가 일어난다(계획 검증 문장 "A=B·B=C·A≠C"는 순서를 못 박지 않는다).
  표시는 정확히 한 번의 상태 전환(``open``→``contradicted``)이다.
- **그룹 합류**: ``same`` 판정의 양 후보가 그룹에 없으면 새로 만들고, 한쪽만
  있으면 그 그룹에 합류한다. **서로 다른 두 그룹을 잇는 ``same``은 둘을 하나로
  합친다**(C 브리프 "``same``을 하나의 review group으로"의 직접 귀결) — 오래된
  그룹(created_at, 동률 시 group_id)이 살아남고 흡수된 그룹은 ``closed``가
  된다. 저장소에 member 삭제면이 없어 흡수된 그룹의 member 행은 남지만
  ``closed`` 그룹은 이후 소속 판정에서 제외되므로 두 그룹이 다시 갈라지지
  않는다.
- relation의 ``source`` 리터럴은 ``identity_judge``다.
- **run당 판정 상한**(S-1 D3, 오너 2026-09-05): 한 run 이 새로 판정하는 pair 는
  ``DEFAULT_MAX_NEW_RELATIONS_PER_RUN``(20)을 넘지 못한다. 같은 이름의
  ``needs_review`` 풀이 run마다 누적되면 run 1회의 과금으로 수백 쌍의 판정이
  팬아웃됐다(감사 §A.4). 초과분은 **이월**이다 — relation 이 없는 쌍은 그 한쪽이
  다시 focal 로 기록되는 다음 run(재분석 트리거)의 shortlist에서 다시 선정된다.
  상한은 지연이지 폐기가 아니다; 다만 양쪽 다 다시 기록되지 않으면 그 쌍은
  relation 없이 남는다(판정 이전 상태 그대로 — 그룹 병합만 늦어진다).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Awaitable, Protocol

from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroup,
    CandidateIdentityGroupService,
    IdentityGroupStatus,
    IdentityRelationVerdict,
    normalize_relation_pair,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
)
from services.application.app.analysis.repository import AnalysisRepository
from services.application.app.memory.scope import character_key

#: S-1 D3(오너 2026-09-05 = 지금 시행). run 하나가 새로 판정할 수 있는 pair 수.
#: 판정은 성공 경로 뒤·격리 경계 안이라 상한을 걸어도 run 결과는 무변이다.
DEFAULT_MAX_NEW_RELATIONS_PER_RUN = 20

#: 추출기가 "이 회차가 저 떡밥의 답"이라고 지목해 만든 relation 의 출처
#: (추출 프롬프트 v10, 2026-12-05). judge 판정(``identity_judge``)과 구별된다.
RESOLUTION_LINK_SOURCE = "extractor_resolution"

#: 같은 이름 키라서 판정 없이 묶은 relation 의 출처(동명이인 브리프 D1=A,
#: 2026-12-06). 인물 관찰의 새 relation 은 전부 이것이다.
SAME_NAME_SOURCE = "same_name"


@dataclass(slots=True)
class JudgingBudget:
    """run 하나의 새 판정 잔여 예산. 뮤터블이다 — runner 가 run 시작 시 하나
    만들어 후보마다 같은 것을 넘기므로 상한이 **run 단위**로 걸린다."""

    remaining: int


class CandidateIdentityJudgingError(RuntimeError):
    pass


class CandidateNotFoundForIdentityJudging(CandidateIdentityJudgingError):
    pass


class CandidateNotNeedsReviewError(CandidateIdentityJudgingError):
    pass


class IdentityJudgeNotConfigured(CandidateIdentityJudgingError):
    """판정이 필요한 pair가 있는데 judge가 주입되지 않았다."""


class InvalidIdentityJudgement(CandidateIdentityJudgingError):
    """judge가 verdict 축 밖의 값을 돌려줬다(parse error 축의 seam 대응)."""


@dataclass(frozen=True, slots=True)
class IdentityJudgement:
    verdict: IdentityRelationVerdict
    rationale: str


class IdentityJudge(Protocol):
    """후보↔후보 동일성 판정 seam — sync(fake)·async(gateway judge) 겸용."""

    def judge(
        self, *, left: AnalysisCandidate, right: AnalysisCandidate
    ) -> IdentityJudgement | Awaitable[IdentityJudgement]: ...


class CandidateShortlistRetriever(Protocol):
    """event/open_question 축의 선택적 retriever.

    pool은 서비스가 거른 같은 project/type의 ``needs_review`` 후보(자기 자신
    제외)다. 반환값은 pool 안의 후보만 살리고 나머지는 버린다. 주입되지 않으면
    이 타입의 shortlist는 비게 된다(no-op).
    """

    def shortlist(
        self,
        *,
        project_id: str,
        candidate: AnalysisCandidate,
        pool: tuple[AnalysisCandidate, ...],
    ) -> tuple[AnalysisCandidate, ...]: ...


@dataclass(frozen=True, slots=True)
class CandidateIdentityJudgingResult:
    focal_candidate_id: str
    candidate_type: AnalysisCandidateType
    shortlisted_candidate_ids: tuple[str, ...]
    judged_pair_ids: tuple[tuple[str, str], ...]
    reused_pair_ids: tuple[tuple[str, str], ...]
    group_id: str | None


class CandidateIdentityJudgingService:
    def __init__(
        self,
        *,
        group_service: CandidateIdentityGroupService,
        candidate_repository: AnalysisRepository,
        judge: IdentityJudge | None = None,
        shortlist_retriever: CandidateShortlistRetriever | None = None,
    ) -> None:
        self._groups = group_service
        self._candidates = candidate_repository
        self._judge = judge
        self._shortlist_retriever = shortlist_retriever

    async def judge_candidate(
        self, *, project_id: str, candidate_id: str,
        budget: JudgingBudget | None = None,
    ) -> CandidateIdentityJudgingResult:
        """focal 하나의 shortlist를 판정한다.

        ``budget`` 는 **run 단위** 새 판정 상한이다(S-1 D3). ``None`` 이면
        제한 없음 — 순수 도메인 시맨틱을 잠그는 테스트가 쓰는 자리고, runner 는
        항상 ``JudgingBudget(DEFAULT_MAX_NEW_RELATIONS_PER_RUN)`` 을 만들어
        같은 것을 후보마다 넘긴다.
        """
        focal = self._candidates.get_candidate(candidate_id)
        if focal is None or focal.project_id != project_id:
            raise CandidateNotFoundForIdentityJudging(
                "candidate not found for identity judging"
            )
        if focal.status is not AnalysisCandidateStatus.NEEDS_REVIEW:
            raise CandidateNotNeedsReviewError(
                "identity judging targets needs_review candidates only"
            )
        pool = self._same_type_pool(project_id, focal)
        shortlist = self._shortlist(project_id, focal, pool)
        if focal.candidate_type is AnalysisCandidateType.CHARACTER_OBSERVATION:
            return self._link_same_name(project_id, focal, shortlist)

        judged: list[tuple[str, str]] = []
        reused: list[tuple[str, str]] = []
        # 그룹 대표 규칙(2026-12-05 실연재 코퍼스): 새 판정은 그룹당 1회만 한다.
        # 그룹은 same 의 연결 성분이라 대표와의 same 하나로 성분 전체에 합류하고,
        # 나머지 구성원과의 판정은 새 정보 없이 예산만 쓴다(같은 이름 후보 n개가
        # O(n²) 판정으로 불어 run 예산을 인물 하나가 독식했다). 저장된 relation 의
        # 재사용은 비용이 없으므로 이 규칙 밖이다 — 자가 치유 경로는 그대로다.
        represented: set[str] = set()
        for other in shortlist:
            left, right = normalize_relation_pair(focal.id, other.id)
            pair = (left, right)
            relation = self._groups.get_relation(
                project_id, focal.candidate_type, left, right
            )
            other_group = self._group_of(project_id, focal.candidate_type, other.id)
            if relation is None and other_group is not None:
                focal_group = self._group_of(
                    project_id, focal.candidate_type, focal.id
                )
                if other_group.group_id in represented or (
                    focal_group is not None
                    and focal_group.group_id == other_group.group_id
                ):
                    continue
            if other_group is not None:
                represented.add(other_group.group_id)
            if relation is None:
                # S-1 D3: run 예산이 바닥나면 이번 run 은 여기서 멈춘다. 남는 쌍은
                # 그 한쪽이 다시 focal 로 기록되는 다음 run이 이어받는다(이월).
                if budget is not None and budget.remaining <= 0:
                    break
                judgement = await self._judge_pair(focal, other)
                if budget is not None:
                    budget.remaining -= 1
                judged.append(pair)
                group_id = None
                if judgement.verdict is IdentityRelationVerdict.SAME:
                    # relation.group_id에 싣기 위해 그룹을 먼저 확정한다.
                    group_id = self._ensure_same_group(
                        project_id, focal.candidate_type, left, right
                    ).group_id
                relation = self._groups.record_relation(
                    project_id=project_id,
                    candidate_type=focal.candidate_type,
                    left_candidate_id=left,
                    right_candidate_id=right,
                    verdict=judgement.verdict,
                    rationale=judgement.rationale,
                    source="identity_judge",
                    group_id=group_id,
                )
            else:
                # 판정 재사용 — judge 재호출 없이 효과만 멱등하게 다시 적용한다.
                reused.append(pair)
                if relation.verdict is IdentityRelationVerdict.SAME:
                    self._ensure_same_group(
                        project_id, focal.candidate_type, left, right
                    )
            if relation.verdict is not IdentityRelationVerdict.UNCERTAIN:
                # same(삼각형 완성)·different(성분 충돌) 양 방향의 모순을 본다.
                self._mark_contradictions(project_id, focal.candidate_type)

        group = self._group_of(project_id, focal.candidate_type, focal.id)
        return CandidateIdentityJudgingResult(
            focal_candidate_id=focal.id,
            candidate_type=focal.candidate_type,
            shortlisted_candidate_ids=tuple(c.id for c in shortlist),
            judged_pair_ids=tuple(judged),
            reused_pair_ids=tuple(reused),
            group_id=group.group_id if group is not None else None,
        )

    def _link_same_name(
        self, project_id: str, focal: AnalysisCandidate,
        shortlist: tuple[AnalysisCandidate, ...],
    ) -> CandidateIdentityJudgingResult:
        """같은 이름 키 = 같은 인물(동명이인 브리프 D1=A, 2026-12-06).

        shortlist 는 이미 이름 키가 같은 후보뿐이라 AI 판정을 부르지 않는다.
        예산도 쓰지 않는다 — 상한은 과금 보호였다. 저장된 relation 의 판정은 보지
        않고 묶는다: 이 규칙 이전의 different·uncertain 이 같은 이름을 다시 가르지
        않게 한다. relation 은 그룹마다 하나만 새로 남긴다(``same_name``) — 그룹은
        연결 성분이라 하나로 충분하고, 멤버마다 남기면 이름 하나가 O(n²) 행이 된다.
        모순 표시는 돌리지 않는다 — 인물 그룹은 contradicted 가 되지 않는다.
        """
        linked: list[tuple[str, str]] = []
        reused: list[tuple[str, str]] = []
        candidate_type = focal.candidate_type
        for other in shortlist:
            focal_group = self._group_of(project_id, candidate_type, focal.id)
            other_group = self._group_of(project_id, candidate_type, other.id)
            if (
                focal_group is not None
                and other_group is not None
                and focal_group.group_id == other_group.group_id
            ):
                continue
            left, right = normalize_relation_pair(focal.id, other.id)
            group = self._ensure_same_group(project_id, candidate_type, left, right)
            if self._groups.get_relation(project_id, candidate_type, left, right) is None:
                self._groups.record_relation(
                    project_id=project_id,
                    candidate_type=candidate_type,
                    left_candidate_id=left,
                    right_candidate_id=right,
                    verdict=IdentityRelationVerdict.SAME,
                    rationale="같은 이름이다.",
                    source=SAME_NAME_SOURCE,
                    group_id=group.group_id,
                )
                linked.append((left, right))
            else:
                reused.append((left, right))
        group = self._group_of(project_id, candidate_type, focal.id)
        return CandidateIdentityJudgingResult(
            focal_candidate_id=focal.id,
            candidate_type=candidate_type,
            shortlisted_candidate_ids=tuple(c.id for c in shortlist),
            judged_pair_ids=tuple(linked),
            reused_pair_ids=tuple(reused),
            group_id=group.group_id if group is not None else None,
        )

    def link_resolution(
        self, *, project_id: str, answer_candidate_id: str,
        question_candidate_id: str,
    ) -> CandidateIdentityGroup | None:
        """회수된 답을 원래 떡밥과 같은 그룹으로 잇는다 — LLM 판정 없이.

        추출기가 요청의 ``open_questions`` 순번으로 지목한 결정적 연결이다. 질문이
        그 사이 승인·거절됐거나(needs_review 이탈) 다른 프로젝트·타입이면 잇지
        않고 ``None`` — 분석 job 은 이미 성공했고 연결은 부가 정보다.
        """
        answer = self._candidates.get_candidate(answer_candidate_id)
        question = self._candidates.get_candidate(question_candidate_id)
        for candidate in (answer, question):
            if (
                candidate is None
                or candidate.project_id != project_id
                or candidate.status is not AnalysisCandidateStatus.NEEDS_REVIEW
                or candidate.candidate_type
                is not AnalysisCandidateType.OPEN_QUESTION_OBSERVATION
            ):
                return None
        candidate_type = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION
        left, right = normalize_relation_pair(answer_candidate_id, question_candidate_id)
        group = self._ensure_same_group(project_id, candidate_type, left, right)
        if self._groups.get_relation(project_id, candidate_type, left, right) is None:
            self._groups.record_relation(
                project_id=project_id,
                candidate_type=candidate_type,
                left_candidate_id=left,
                right_candidate_id=right,
                verdict=IdentityRelationVerdict.SAME,
                rationale="추출기가 이 회차를 이 떡밥의 답으로 지목했다.",
                source=RESOLUTION_LINK_SOURCE,
                group_id=group.group_id,
            )
        return group

    # --- shortlist -------------------------------------------------------

    def _same_type_pool(
        self, project_id: str, focal: AnalysisCandidate
    ) -> tuple[AnalysisCandidate, ...]:
        # 같은 job 자기 후보도 비교 대상이 될 수 있다 — 같은 candidate id만 뺀다.
        return tuple(
            sorted(
                (
                    candidate
                    for candidate in self._candidates.list_needs_review_candidates(
                        project_id
                    )
                    if candidate.candidate_type is focal.candidate_type
                    and candidate.id != focal.id
                ),
                key=lambda candidate: candidate.id,
            )
        )

    def _shortlist(
        self,
        project_id: str,
        focal: AnalysisCandidate,
        pool: tuple[AnalysisCandidate, ...],
    ) -> tuple[AnalysisCandidate, ...]:
        if focal.candidate_type is AnalysisCandidateType.CHARACTER_OBSERVATION:
            target = _normalized_character_name(focal)
            if target is None:
                return ()
            return tuple(
                candidate
                for candidate in pool
                if _normalized_character_name(candidate) == target
            )
        if focal.candidate_type is AnalysisCandidateType.OPEN_QUESTION_OBSERVATION:
            # 떡밥은 판정하지 않는다(판정 비용 브리프 B, 2026-12-06). 30화에서 71건 중
            # same 1건이었다 — 추출기가 기존 떡밥 목록을 보고(v10) 답은 회수 연결이
            # 잇는다. 같은 떡밥의 재진술은 사람이 검토함에서 정리한다.
            return ()
        if self._shortlist_retriever is None:
            # adapter가 없으면 빈 shortlist — 실패가 아니라 no-op이다.
            return ()
        selected = self._shortlist_retriever.shortlist(
            project_id=project_id, candidate=focal, pool=pool
        )
        allowed = {candidate.id for candidate in pool}
        return tuple(
            candidate for candidate in selected if candidate.id in allowed
        )

    # --- 판정 seam ---------------------------------------------------------

    async def _judge_pair(
        self, focal: AnalysisCandidate, other: AnalysisCandidate
    ) -> IdentityJudgement:
        if self._judge is None:
            raise IdentityJudgeNotConfigured(
                "identity judging needs a judge but none is configured"
            )
        result = self._judge.judge(left=focal, right=other)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result.verdict, IdentityRelationVerdict) or not (
            isinstance(result.rationale, str)
        ):
            raise InvalidIdentityJudgement(
                f"identity judge returned {result.verdict!r}, which is not a "
                "valid identity relation verdict"
            )
        return result

    # --- 그룹 연결·모순 ----------------------------------------------------

    def _group_of(
        self,
        project_id: str,
        candidate_type: AnalysisCandidateType,
        candidate_id: str,
    ) -> CandidateIdentityGroup | None:
        for group in self._groups.list_groups(project_id):
            if group.candidate_type is not candidate_type:
                continue
            if group.status is IdentityGroupStatus.CLOSED:
                # 병합으로 흡수된 껍데기 — 소속 판정에서 제외한다.
                continue
            for member in self._groups.list_members(project_id, group.group_id):
                if member.candidate_id == candidate_id:
                    return group
        return None

    def _ensure_same_group(
        self,
        project_id: str,
        candidate_type: AnalysisCandidateType,
        left_id: str,
        right_id: str,
    ) -> CandidateIdentityGroup:
        group_left = self._group_of(project_id, candidate_type, left_id)
        group_right = self._group_of(project_id, candidate_type, right_id)
        if group_left is not None and group_right is not None:
            if group_left.group_id == group_right.group_id:
                return group_left
            # 서로 다른 두 그룹을 잇는 same — 오래된 그룹이 살아남는다.
            keep, drop = sorted(
                (group_left, group_right),
                key=lambda group: (group.created_at, group.group_id),
            )
            for member in self._groups.list_members(project_id, drop.group_id):
                self._groups.add_member(
                    project_id=project_id,
                    group_id=keep.group_id,
                    candidate_id=member.candidate_id,
                    candidate_type=candidate_type,
                )
            self._groups.set_group_status(
                project_id, drop.group_id, IdentityGroupStatus.CLOSED
            )
            return keep
        if group_left is None and group_right is None:
            group = self._groups.create_group(project_id, candidate_type)
            for candidate_id in (left_id, right_id):
                self._groups.add_member(
                    project_id=project_id,
                    group_id=group.group_id,
                    candidate_id=candidate_id,
                    candidate_type=candidate_type,
                )
            return group
        group = group_left or group_right
        joining = right_id if group_left is not None else left_id
        self._groups.add_member(
            project_id=project_id,
            group_id=group.group_id,
            candidate_id=joining,
            candidate_type=candidate_type,
        )
        return group

    def _mark_contradictions(
        self, project_id: str, candidate_type: AnalysisCandidateType
    ) -> None:
        for relation in self._groups.list_relations(project_id):
            if relation.candidate_type is not candidate_type:
                continue
            if relation.verdict is not IdentityRelationVerdict.DIFFERENT:
                continue
            if not self._same_component(
                project_id,
                candidate_type,
                relation.left_candidate_id,
                relation.right_candidate_id,
            ):
                continue
            group = self._group_of(
                project_id, candidate_type, relation.left_candidate_id
            )
            # open일 때만 올린다 — 이미 contradicted면 재표시하지 않는다(멱등).
            if group is not None and group.status is IdentityGroupStatus.OPEN:
                self._groups.set_group_status(
                    project_id, group.group_id, IdentityGroupStatus.CONTRADICTED
                )

    def _same_component(
        self,
        project_id: str,
        candidate_type: AnalysisCandidateType,
        left_id: str,
        right_id: str,
    ) -> bool:
        """``same`` relation들로 이은 연결 성분 안에서 둘이 이어지는가(BFS)."""
        if left_id == right_id:
            return True
        adjacency: dict[str, set[str]] = {}
        for relation in self._groups.list_relations(project_id):
            if relation.candidate_type is not candidate_type:
                continue
            if relation.verdict is not IdentityRelationVerdict.SAME:
                continue
            adjacency.setdefault(relation.left_candidate_id, set()).add(
                relation.right_candidate_id
            )
            adjacency.setdefault(relation.right_candidate_id, set()).add(
                relation.left_candidate_id
            )
        stack = [left_id]
        seen = {left_id}
        while stack:
            node = stack.pop()
            for neighbor in adjacency.get(node, ()):
                if neighbor == right_id:
                    return True
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        return False


def _normalized_character_name(candidate: AnalysisCandidate) -> str | None:
    return character_key(candidate.payload)
