"""미승인 후보 정체성 그룹 Slice 1 — shortlist와 판정 서비스.

계획: ``docs/plans/pending-candidate-identity-grouping-implementation-phases.md``
Slice 1. runner·HTTP 배선은 이 Slice 밖이다. 잠그는 계약:

1. shortlist는 같은 project/type의 ``needs_review`` 후보만 — character는 정규화
   이름 신호, event/open-question은 주입 retriever(없으면 no-op).
2. 같은 job의 후보도 비교 대상이나 같은 candidate id는 제외한다.
3. judge 미구성은 판정이 필요한 pair가 있을 때만 명시 오류 — shortlist가 비면
   오류 없이 no-op다.
4. ``same``만 group member로 연결하고 ``uncertain``은 relation만 남긴다.
5. 같은 pair 재실행은 멱등 — judge 재호출 없이 저장 판정을 재사용한다.
6. A=B·B=C·A≠C 추이성 모순이 group ``contradicted``로 남는다(도착 순서 무관).
7. ``same``이 서로 다른 두 group을 잇면 하나로 합친다 — 오래된 group이 살아남고
   흡수된 group은 ``closed`` 껍데기가 되며 이후 후보 소속 판정에서 제외된다.

양방향:
- under — 정규화·격리·재사용·그룹 연결·모순 표시·병합을 무력화하면 각 셀이
  재실패한다.
- over — 예: 재사용을 "모든 pair 재판정"으로 바꾸는 순간 멱등 셀이, 소속 판정이
  ``closed`` 껍데기를 다시 보는 순간 병합 셀이 실패한다.
"""

import asyncio
import unittest
from datetime import UTC, datetime

from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityGroupStatus,
    IdentityRelationVerdict,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.identity_judging import (
    CandidateIdentityJudgingService,
    JudgingBudget,
    CandidateNotNeedsReviewError,
    CandidateNotFoundForIdentityJudging,
    IdentityJudgeNotConfigured,
    IdentityJudgement,
    InvalidIdentityJudgement,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.analysis.service import InMemoryAnalysisRepository
from services.application.app.memory.scope import normalize_name

CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
EVENT = AnalysisCandidateType.EVENT_OBSERVATION
QUESTION = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION


class _FixedClock:
    """시각을 한 칸씩 전진 — added_at/created_at 보존을 잰다."""

    def __init__(self) -> None:
        self._ticks = iter(range(0, 300, 10))
        self.now = datetime(2026, 9, 3, 9, next(self._ticks), tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self) -> None:
        self.now = datetime(2026, 9, 3, 9, next(self._ticks), tzinfo=UTC)


class _ScriptedJudge:
    """정렬 pair → 판정 표. 호출 pair를 기록해 재호출 멱등을 잰다."""

    def __init__(self, table, *, async_mode: bool = False) -> None:
        # table: {(작은 id, 큰 id): IdentityJudgement}
        self._table = dict(table)
        self._async = async_mode
        self.calls: list[tuple[str, str]] = []

    def judge(self, *, left, right):
        key = tuple(sorted((left.id, right.id)))
        self.calls.append(key)
        result = self._table[key]

        async def _deferred():
            return result

        return _deferred() if self._async else result


class _ScriptedRetriever:
    """focal id → pool 중 shortlist로 돌려줄 id 목록. 받은 pool도 기록한다."""

    def __init__(self, selection: dict[str, tuple[str, ...]]) -> None:
        self._selection = dict(selection)
        self.pools: dict[str, tuple[str, ...]] = {}

    def shortlist(self, *, project_id, candidate, pool):
        self.pools[candidate.id] = tuple(c.id for c in pool)
        wanted = self._selection.get(candidate.id, ())
        by_id = {c.id: c for c in pool}
        return tuple(by_id[i] for i in wanted if i in by_id)


_DEFAULT = object()


class _SameTextRetriever:
    """정규화한 사건 문장이 같은 후보를 고른다.

    판정 규칙(재사용·예산·대표·모순·병합)은 이제 사건·떡밥의 것이다(인물은 판정
    없이 이름으로 묶는다, 동명이인 브리프 D1=A). 그 셀들은 원래 인물의 "같은
    이름" shortlist 위에 서 있었으므로 같은 모양의 shortlist 를 사건에 준다."""

    def shortlist(self, *, project_id, candidate, pool):
        def key(c):
            return normalize_name(c.payload.get("event", ""))
        return tuple(c for c in pool if key(c) == key(candidate))


def _candidate(
    *,
    candidate_id: str,
    project_id: str = "p1",
    job_id: str = "job-1",
    candidate_type: AnalysisCandidateType = EVENT,
    payload: dict | None = None,
    status: AnalysisCandidateStatus = AnalysisCandidateStatus.NEEDS_REVIEW,
) -> AnalysisCandidate:
    if payload is None:
        payload = {"event": "Ariel"}
    return AnalysisCandidate(
        id=candidate_id,
        project_id=project_id,
        job_id=job_id,
        task_id="task-1",
        candidate_type=candidate_type,
        action=AnalysisCandidateAction.CREATE,
        status=status,
        provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.5,
        source_ref_ids=("source-ref-1",),
        payload=payload,
    )


def _pair(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))


class IdentityJudgingTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FixedClock()
        self.groups = CandidateIdentityGroupService(
            InMemoryCandidateIdentityGroupRepository(), clock=self.clock
        )
        self.repo = InMemoryAnalysisRepository()

    def _service(
        self, judge=None, retriever=_DEFAULT
    ) -> CandidateIdentityJudgingService:
        if retriever is _DEFAULT:
            retriever = _SameTextRetriever()
        return CandidateIdentityJudgingService(
            group_service=self.groups,
            candidate_repository=self.repo,
            judge=judge,
            shortlist_retriever=retriever,
        )

    def _judge_candidate(self, service, *, candidate_id, project_id="p1",
                         budget=None):
        return asyncio.run(
            service.judge_candidate(
                project_id=project_id, candidate_id=candidate_id, budget=budget
            )
        )

    def _store(self, *candidates: AnalysisCandidate) -> None:
        for candidate in candidates:
            self.repo.put_candidate(candidate, logical_key=candidate.id)


class ShortlistTest(IdentityJudgingTestBase):
    def test_shortlist_keeps_only_what_the_retriever_selects(self) -> None:
        focal = _candidate(candidate_id="cand-a", payload={"event": "Ariel"})
        same_name = _candidate(candidate_id="cand-b", payload={"event": "  ariel "})
        other_name = _candidate(candidate_id="cand-c", payload={"event": "에리엘"})
        self._store(focal, same_name, other_name)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.UNCERTAIN, "표기만 다름")}
        )

        result = self._judge_candidate(
            self._service(judge=judge), candidate_id="cand-a"
        )

        self.assertEqual(result.shortlisted_candidate_ids, ("cand-b",))
        self.assertEqual(judge.calls, [_pair("cand-a", "cand-b")])

    def test_shortlist_is_isolated_by_project(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        stranger = _candidate(candidate_id="cand-b", project_id="p2")
        self._store(focal, stranger)
        judge = _ScriptedJudge({})

        result = self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")

        self.assertEqual(result.shortlisted_candidate_ids, ())
        self.assertEqual(judge.calls, [])

    def test_shortlist_is_isolated_by_candidate_type(self) -> None:
        character = _candidate(
            candidate_id="cand-a", candidate_type=CHARACTER,
            payload={"name": "Ariel", "observation": "brave"},
        )
        event_focal = _candidate(
            candidate_id="cand-b",
            candidate_type=EVENT,
            payload={"event": "폭풍의 밤"},
        )
        event_other = _candidate(
            candidate_id="cand-c",
            candidate_type=EVENT,
            payload={"event": "폭풍이 지나갔다"},
        )
        self._store(character, event_focal, event_other)
        retriever = _ScriptedRetriever({"cand-b": ("cand-c",)})
        judge = _ScriptedJudge(
            {_pair("cand-b", "cand-c"): IdentityJudgement(IdentityRelationVerdict.UNCERTAIN, "사건 비교")}
        )

        self._judge_candidate(
            self._service(judge=judge, retriever=retriever), candidate_id="cand-b"
        )

        # retriever가 받은 pool에는 같은 type의 needs_review 후보만 있다.
        self.assertEqual(retriever.pools["cand-b"], ("cand-c",))

    def test_same_job_candidates_are_eligible_but_self_is_excluded(self) -> None:
        focal = _candidate(candidate_id="cand-a", job_id="job-1")
        sibling = _candidate(candidate_id="cand-b", job_id="job-1")
        self._store(focal, sibling)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.UNCERTAIN, "같은 job")}
        )

        result = self._judge_candidate(
            self._service(judge=judge), candidate_id="cand-a"
        )

        self.assertEqual(result.shortlisted_candidate_ids, ("cand-b",))
        self.assertEqual(judge.calls, [_pair("cand-a", "cand-b")])

    def test_empty_shortlist_is_noop_without_judge(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        other = _candidate(candidate_id="cand-b", payload={"event": "유나"})
        self._store(focal, other)

        result = self._judge_candidate(self._service(), candidate_id="cand-a")

        self.assertEqual(result.shortlisted_candidate_ids, ())
        self.assertIsNone(result.group_id)
        self.assertEqual(self.groups.list_groups("p1"), ())
        self.assertEqual(self.groups.list_relations("p1"), ())

    def test_event_without_retriever_is_noop_not_fail_closed(self) -> None:
        # B1 폐쇄(검증 2026-09-03): event/open-question은 adapter(retriever)가
        # 없으면 빈 shortlist no-op이다 — fail-closed 오류가 아니고, judge가
        # 없어도 "판정할 pair가 있을 때만" 오류 조건에 걸리지 않는다.
        focal = _candidate(
            candidate_id="cand-a",
            candidate_type=EVENT,
            payload={"event": "폭풍의 밤"},
        )
        other = _candidate(
            candidate_id="cand-b",
            candidate_type=EVENT,
            payload={"event": "폭풍의 밤 지나고"},
        )
        self._store(focal, other)

        result = self._judge_candidate(
            self._service(retriever=None), candidate_id="cand-a"
        )

        self.assertEqual(result.shortlisted_candidate_ids, ())
        self.assertIsNone(result.group_id)
        self.assertEqual(self.groups.list_groups("p1"), ())
        self.assertEqual(self.groups.list_relations("p1"), ())


class JudgementApplicationTest(IdentityJudgingTestBase):
    def test_missing_judge_is_an_explicit_error_only_when_pairs_exist(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": " ariel "})
        self._store(focal, twin)

        with self.assertRaises(IdentityJudgeNotConfigured):
            self._judge_candidate(self._service(), candidate_id="cand-a")

    def test_same_verdict_connects_group_members(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(focal, twin)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.SAME, "같은 인물 'Ariel'")}
        )

        result = self._judge_candidate(
            self._service(judge=judge), candidate_id="cand-a"
        )

        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.OPEN)
        self.assertEqual(
            tuple(m.candidate_id for m in self.groups.list_members("p1", group.group_id)),
            ("cand-a", "cand-b"),
        )
        self.assertEqual(result.group_id, group.group_id)
        (relation,) = self.groups.list_relations("p1")
        self.assertEqual(relation.verdict, IdentityRelationVerdict.SAME)
        self.assertEqual(relation.group_id, group.group_id)

    def test_different_and_uncertain_leave_relation_only(self) -> None:
        a = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        c = _candidate(candidate_id="cand-c", payload={"event": "ARIEL"})
        self._store(a, b, c)
        judge = _ScriptedJudge(
            {
                _pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "다른 인물"),
                _pair("cand-a", "cand-c"): IdentityJudgement(IdentityRelationVerdict.UNCERTAIN, "근거 부족"),
            }
        )

        result = self._judge_candidate(
            self._service(judge=judge), candidate_id="cand-a"
        )

        self.assertEqual(self.groups.list_groups("p1"), ())
        self.assertIsNone(result.group_id)
        by_pair = {
            (r.left_candidate_id, r.right_candidate_id): r
            for r in self.groups.list_relations("p1")
        }
        different = by_pair[("cand-a", "cand-b")]
        uncertain = by_pair[("cand-a", "cand-c")]
        self.assertEqual(different.verdict, IdentityRelationVerdict.DIFFERENT)
        self.assertIsNone(different.group_id)
        self.assertEqual(uncertain.verdict, IdentityRelationVerdict.UNCERTAIN)
        self.assertIsNone(uncertain.group_id)

    def test_invalid_judgement_is_rejected(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(focal, twin)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement("maybe", "허위 verdict")}  # type: ignore[arg-type]
        )

        with self.assertRaises(InvalidIdentityJudgement):
            self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")
        # 거부된 판정은 relation으로 남지 않는다.
        self.assertEqual(self.groups.list_relations("p1"), ())

    def test_judge_exception_propagates(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(focal, twin)
        judge = _ScriptedJudge({})
        judge.judge = lambda **_: (_ for _ in ()).throw(RuntimeError("provider boom"))

        with self.assertRaises(RuntimeError):
            self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")

    def test_awaitable_judge_result_is_awaited(self) -> None:
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(focal, twin)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.SAME, "비동기 판정")},
            async_mode=True,
        )

        result = self._judge_candidate(
            self._service(judge=judge), candidate_id="cand-a"
        )

        self.assertIsNotNone(result.group_id)
        self.assertEqual(judge.calls, [_pair("cand-a", "cand-b")])

    def test_relation_source_literal_is_identity_judge(self) -> None:
        # B2 폐쇄(검증 2026-09-03): relation의 source 리터럴은 identity_judge다.
        focal = _candidate(candidate_id="cand-a")
        twin = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(focal, twin)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.UNCERTAIN, "근거 부족")}
        )

        self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")

        (relation,) = self.groups.list_relations("p1")
        self.assertEqual(relation.source, "identity_judge")

    def test_focal_must_exist_and_be_needs_review(self) -> None:
        with self.assertRaises(CandidateNotFoundForIdentityJudging):
            self._judge_candidate(self._service(), candidate_id="cand-none")

        stored_elsewhere = _candidate(candidate_id="cand-x", project_id="p2")
        self._store(stored_elsewhere)
        with self.assertRaises(CandidateNotFoundForIdentityJudging):
            self._judge_candidate(self._service(), candidate_id="cand-x")

        rejected = _candidate(candidate_id="cand-r", status=AnalysisCandidateStatus.REJECTED)
        self._store(rejected)
        with self.assertRaises(CandidateNotNeedsReviewError):
            self._judge_candidate(self._service(), candidate_id="cand-r")


class RunBudgetTest(IdentityJudgingTestBase):
    """S-1 D3(오너 2026-09-05) — run 예산: 새 판정 상한과 이월(감사 §A.4).

    같은 이름의 needs_review 풀이 run마다 누적되면 run 1회의 과금으로 수백 쌍의
    판정이 팬아웃됐다. 상한은 run 단위 예산이고, 남는 쌍은 한쪽이 다시 focal 로
    기록될 때 이어받는다(이월).
    """

    def test_the_budget_stops_new_judgements_mid_shortlist(self):
        """under-strict: 예산 검사를 지우면 4쌍이 전부 판정된다. over-strict:
        통과한 run 이라도 판정 수가 상한과 다르면 이 단정이 실패한다."""
        focal = _candidate(candidate_id="cand-a")
        others = tuple(
            _candidate(candidate_id=f"cand-{name}")
            for name in ("b", "c", "d", "e")
        )
        self._store(focal, *others)
        table = {
            _pair(focal.id, other.id): IdentityJudgement(
                IdentityRelationVerdict.DIFFERENT, "scripted")
            for other in others
        }
        judge = _ScriptedJudge(table)
        service = self._service(judge=judge)

        result = self._judge_candidate(
            service, candidate_id=focal.id, budget=JudgingBudget(1))

        self.assertEqual(len(judge.calls), 1)
        self.assertEqual(len(result.judged_pair_ids), 1)

    def test_reuse_does_not_consume_the_budget(self):
        """저장된 relation 의 재사용은 judge 재호출도 예산도 안 탄다 — 상한이
        '새 판정'에만 걸린다는 계약(과잉 방어 방향)."""
        focal = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b")
        c = _candidate(candidate_id="cand-c")
        self._store(focal, b, c)
        self.groups.record_relation(
            project_id="p1", candidate_type=EVENT,
            left_candidate_id="cand-a", right_candidate_id="cand-b",
            verdict=IdentityRelationVerdict.DIFFERENT,
            rationale="known", source="identity_judge", group_id=None)
        table = {_pair("cand-a", "cand-c"): IdentityJudgement(
            IdentityRelationVerdict.DIFFERENT, "scripted")}
        judge = _ScriptedJudge(table)
        service = self._service(judge=judge)

        result = self._judge_candidate(
            service, candidate_id="cand-a", budget=JudgingBudget(1))

        self.assertEqual(result.reused_pair_ids, (_pair("cand-a", "cand-b"),))
        self.assertEqual(result.judged_pair_ids, (_pair("cand-a", "cand-c"),))

    def test_a_fresh_budget_picks_up_the_deferred_pairs(self):
        """이월 — 예산이 바닥난 뒤 같은 focal 을 새 예산으로 다시 판정하면 남은
        쌍이 판정된다(relation 이 없으므로 shortlist 에 다시 선정된다)."""
        focal = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b")
        c = _candidate(candidate_id="cand-c")
        self._store(focal, b, c)
        table = {
            pair: IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "s")
            for pair in (_pair("cand-a", "cand-b"), _pair("cand-a", "cand-c"))
        }
        judge = _ScriptedJudge(table)
        service = self._service(judge=judge)

        self._judge_candidate(
            service, candidate_id="cand-a", budget=JudgingBudget(1))
        self.assertEqual(len(judge.calls), 1)
        self._judge_candidate(
            service, candidate_id="cand-a", budget=JudgingBudget(1))
        self.assertEqual(len(judge.calls), 2)  # 남은 쌍이 이어서 판정됐다
        self.assertEqual(len(self.groups.list_relations("p1")), 2)


class GroupRepresentativeTest(IdentityJudgingTestBase):
    """새 판정은 그룹당 대표 1개와만 한다(2026-12-05 실연재 코퍼스 관측).

    같은 이름 후보가 n개면 종전 shortlist 는 그 전부와 쌍을 만들어 판정이
    O(n²)로 불었고, run 예산(20)을 인물 한 명이 다 써서 같은 run 의 떡밥·사건은
    판정 기회를 잃었다. 그룹은 same 관계의 연결 성분이므로 대표와의 same 하나로
    성분 전체에 합류한다 — 나머지 구성원과의 판정은 새 정보가 없다.
    """

    def _same_name(self, *ids: str) -> tuple[AnalysisCandidate, ...]:
        return tuple(
            _candidate(candidate_id=i, payload={"event": "Ariel"})
            for i in ids
        )

    def _seed_group(self, *ids: str) -> None:
        """ids 를 한 그룹으로 잇는 same relation 을 저장하고 그룹을 만든다."""
        service = self._service(judge=_ScriptedJudge({
            _pair(ids[0], other): IdentityJudgement(IdentityRelationVerdict.SAME, "seed")
            for other in ids[1:]
        }))
        self._judge_candidate(service, candidate_id=ids[0])

    def test_new_focal_judges_one_representative_per_group(self) -> None:
        """under-strict: 대표 규칙을 지우면 그룹 구성원 넷 전부가 판정된다.
        over-strict: 그룹 밖 후보(cand-u)까지 건너뛰면 그 쌍이 빠져 실패한다."""
        self._store(*self._same_name("cand-a", "cand-b", "cand-c", "cand-d"))
        self._seed_group("cand-a", "cand-b", "cand-c", "cand-d")
        self._store(*self._same_name("cand-u", "cand-x"))
        judge = _ScriptedJudge({
            _pair("cand-x", "cand-a"): IdentityJudgement(IdentityRelationVerdict.SAME, "대표"),
            _pair("cand-x", "cand-u"): IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "그룹 밖"),
        })

        result = self._judge_candidate(self._service(judge=judge), candidate_id="cand-x")

        self.assertEqual(
            sorted(judge.calls), [_pair("cand-a", "cand-x"), _pair("cand-u", "cand-x")]
        )
        # 대표와의 same 하나로 성분 전체에 합류했다.
        group = [g for g in self.groups.list_groups("p1") if g.group_id == result.group_id][0]
        self.assertEqual(
            {m.candidate_id for m in self.groups.list_members("p1", group.group_id)},
            {"cand-a", "cand-b", "cand-c", "cand-d", "cand-x"},
        )

    def test_a_different_representative_still_stands_for_its_group(self) -> None:
        """대표가 different 여도 같은 그룹의 다른 구성원에게 다시 묻지 않는다 —
        그룹은 한 정체성으로 취급된다(재질문은 판정 잡음만 늘린다)."""
        self._store(*self._same_name("cand-a", "cand-b", "cand-c"))
        self._seed_group("cand-a", "cand-b", "cand-c")
        self._store(*self._same_name("cand-x"))
        judge = _ScriptedJudge({
            _pair("cand-x", "cand-a"): IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "동명이인"),
        })

        self._judge_candidate(self._service(judge=judge), candidate_id="cand-x")

        self.assertEqual(judge.calls, [_pair("cand-a", "cand-x")])

    def test_members_of_the_focal_own_group_are_not_newly_judged(self) -> None:
        """focal 이 이미 속한 그룹의 구성원과는 새 판정을 만들지 않는다."""
        self._store(*self._same_name("cand-a", "cand-b", "cand-c"))
        self._seed_group("cand-a", "cand-b", "cand-c")
        judge = _ScriptedJudge({})  # 새로 불리면 KeyError 로 실패한다.

        result = self._judge_candidate(self._service(judge=judge), candidate_id="cand-b")

        self.assertEqual(judge.calls, [])
        self.assertEqual(result.judged_pair_ids, ())
        # 저장된 relation(a-b)은 여전히 재사용된다 — 대표 규칙은 새 판정에만 걸린다.
        self.assertEqual(result.reused_pair_ids, (_pair("cand-a", "cand-b"),))

    def test_budget_is_left_for_other_focals_in_the_run(self) -> None:
        """코퍼스 관측의 재현: 같은 이름 그룹이 커도 focal 하나가 판정 1건만
        써서 같은 run 의 다음 focal(다른 사건)이 예산을 받는다."""
        ids = tuple(f"cand-{i:02d}" for i in range(10))
        self._store(*self._same_name(*ids))
        self._seed_group(*ids)
        focal = _candidate(candidate_id="cand-new", payload={"event": "Ariel"})
        q1 = _candidate(candidate_id="cand-q1", payload={"event": "게이트가 열렸다"})
        q2 = _candidate(candidate_id="cand-q2", payload={"event": "게이트가 다시 열렸다"})
        self._store(focal, q1, q2)
        judge = _ScriptedJudge({
            _pair("cand-00", "cand-new"): IdentityJudgement(IdentityRelationVerdict.SAME, "대표"),
            _pair("cand-q1", "cand-q2"): IdentityJudgement(IdentityRelationVerdict.SAME, "같은 사건"),
        })
        service = self._service(
            judge=judge, retriever=_ScriptedRetriever(
                {"cand-q1": ("cand-q2",), "cand-new": ids}))
        budget = JudgingBudget(2)

        self._judge_candidate(service, candidate_id="cand-new", budget=budget)
        self._judge_candidate(service, candidate_id="cand-q1", budget=budget)

        self.assertIn(_pair("cand-q1", "cand-q2"), judge.calls)
        self.assertEqual(budget.remaining, 0)


class IdempotencyTest(IdentityJudgingTestBase):
    def test_rerun_reuses_stored_relation_without_rejudging(self) -> None:
        a = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(a, b)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.SAME, "같은 인물")}
        )
        service = self._service(judge=judge)

        first = self._judge_candidate(service, candidate_id="cand-a")
        self.assertEqual(first.judged_pair_ids, (_pair("cand-a", "cand-b"),))
        (relation_before,) = self.groups.list_relations("p1")
        (group,) = self.groups.list_groups("p1")
        members_before = self.groups.list_members("p1", group.group_id)

        self.clock.advance()
        second = self._judge_candidate(service, candidate_id="cand-a")

        # judge는 한 번만 불렸고, 두 번째 실행은 저장 판정을 재사용했다.
        self.assertEqual(judge.calls, [_pair("cand-a", "cand-b")])
        self.assertEqual(second.judged_pair_ids, ())
        self.assertEqual(second.reused_pair_ids, (_pair("cand-a", "cand-b"),))
        self.assertEqual(len(self.groups.list_relations("p1")), 1)
        (relation_after,) = self.groups.list_relations("p1")
        self.assertEqual(relation_after, relation_before)  # created_at 포함 불변
        self.assertEqual(len(self.groups.list_groups("p1")), 1)  # 그룹 추가 생성 없음
        (group_after,) = self.groups.list_groups("p1")
        self.assertEqual(group_after.revision, group.revision)  # 상태 변경 없음
        self.assertEqual(
            self.groups.list_members("p1", group_after.group_id), members_before
        )  # added_at 불변

    def test_reused_relation_self_heals_group_and_contradiction(self) -> None:
        # B3 폐쇄(검증 2026-09-03) + 하드닝 #2: relation만 쓰고 죽은 실행 상태에서
        # 재실행하면 judge 재호출 없이 그룹 연결·모순 표시가 다시 일어난다.
        a = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        c = _candidate(candidate_id="cand-c", payload={"event": "ARIEL"})
        self._store(a, b, c)
        # 죽은 실행: 판정 3행은 저장됐지만 그룹·멤버·모순 표시는 못 한 상태.
        for left, right, verdict, rationale in (
            ("cand-a", "cand-b", IdentityRelationVerdict.SAME, "A=B"),
            ("cand-b", "cand-c", IdentityRelationVerdict.SAME, "B=C"),
            ("cand-a", "cand-c", IdentityRelationVerdict.DIFFERENT, "A≠C"),
        ):
            self.groups.record_relation(
                project_id="p1",
                candidate_type=EVENT,
                left_candidate_id=left,
                right_candidate_id=right,
                verdict=verdict,
                rationale=rationale,
                source="identity_judge",
            )
        judge = _ScriptedJudge({})  # 재호출되면 KeyError로 즉시 실패한다.

        result = self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")

        # 판정 재사용 — judge는 한 번도 안 불렸고 relation은 3행 무변이다.
        self.assertEqual(judge.calls, [])
        self.assertEqual(
            result.reused_pair_ids,
            (_pair("cand-a", "cand-b"), _pair("cand-a", "cand-c")),
        )
        self.assertEqual(len(self.groups.list_relations("p1")), 3)
        # 그룹 연결 자가 치유 — same pair만 들어오고 different 쪽은 안 들어온다.
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(
            tuple(m.candidate_id for m in self.groups.list_members("p1", group.group_id)),
            ("cand-a", "cand-b"),
        )
        # 모순 표시 자가 치유 — 정확히 한 번 전환.
        self.assertEqual(group.status, IdentityGroupStatus.CONTRADICTED)
        self.assertEqual(group.revision, 1)


class TransitivityContradictionTest(IdentityJudgingTestBase):
    def _same_name(self, *ids: str) -> tuple[AnalysisCandidate, ...]:
        return tuple(
            _candidate(candidate_id=i, payload={"event": "Ariel"})
            for i in ids
        )

    def test_different_after_same_marks_group_contradicted(self) -> None:
        # 계획 순서: A=B, B=C (same) 뒤에 A≠C (different)가 도착한다.
        a, b = self._same_name("cand-a", "cand-b")
        self._store(a, b)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.SAME, "A=B")}
        )
        service = self._service(judge=judge)
        self._judge_candidate(service, candidate_id="cand-a")

        c = _candidate(candidate_id="cand-c", payload={"event": "Ariel"})
        self._store(c)
        judge._table[_pair("cand-b", "cand-c")] = IdentityJudgement(
            IdentityRelationVerdict.SAME, "B=C"
        )
        self._judge_candidate(service, candidate_id="cand-b")
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.OPEN)

        # 그룹 대표 규칙(2026-12-05) 이후 같은 그룹 구성원끼리는 새로 판정하지
        # 않는다 — A≠C 는 규칙 이전에 저장된 판정으로 도착한다(재사용 경로).
        self.groups.record_relation(
            project_id="p1", candidate_type=EVENT,
            left_candidate_id="cand-a", right_candidate_id="cand-c",
            verdict=IdentityRelationVerdict.DIFFERENT, rationale="A≠C",
            source="identity_judge",
        )
        self._judge_candidate(service, candidate_id="cand-c")

        self.assertNotIn(_pair("cand-a", "cand-c"), judge.calls)
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.CONTRADICTED)
        # 모순 표시는 정확히 한 번의 상태 전환이다(재실행·재표시 멱등).
        self.assertEqual(group.revision, 1)
        # relation은 전부 보존된다 — 모순이라고 지우지 않는다.
        verdicts = {
            (r.left_candidate_id, r.right_candidate_id): r.verdict
            for r in self.groups.list_relations("p1")
        }
        self.assertEqual(
            verdicts,
            {
                ("cand-a", "cand-b"): IdentityRelationVerdict.SAME,
                ("cand-b", "cand-c"): IdentityRelationVerdict.SAME,
                ("cand-a", "cand-c"): IdentityRelationVerdict.DIFFERENT,
            },
        )

    def test_same_closing_a_different_triangle_also_contradicts(self) -> None:
        # 도착 역순: A≠C가 먼저 기록되고 B=C same이 삼각형을 닫는다.
        a, b, c = self._same_name("cand-a", "cand-b", "cand-c")
        self._store(a, b, c)
        judge = _ScriptedJudge(
            {
                _pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.SAME, "A=B"),
                _pair("cand-a", "cand-c"): IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "A≠C"),
            }
        )
        service = self._service(judge=judge)
        self._judge_candidate(service, candidate_id="cand-a")
        # 아직 B=C가 없어 성분이 a-b뿐 — 모순 아니다.
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.OPEN)

        judge._table[_pair("cand-b", "cand-c")] = IdentityJudgement(
            IdentityRelationVerdict.SAME, "B=C"
        )
        self._judge_candidate(service, candidate_id="cand-b")

        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.CONTRADICTED)
        self.assertEqual(
            tuple(
                m.candidate_id for m in self.groups.list_members("p1", group.group_id)
            ),
            ("cand-a", "cand-b", "cand-c"),
        )

    def test_plain_different_pair_never_contradicts(self) -> None:
        # over-strict 방향 — same 성분이 없는 different는 그냥 relation이다.
        a = _candidate(candidate_id="cand-a")
        b = _candidate(candidate_id="cand-b", payload={"event": "ariel"})
        self._store(a, b)
        judge = _ScriptedJudge(
            {_pair("cand-a", "cand-b"): IdentityJudgement(IdentityRelationVerdict.DIFFERENT, "다른 인물")}
        )

        self._judge_candidate(self._service(judge=judge), candidate_id="cand-a")

        self.assertEqual(self.groups.list_groups("p1"), ())


class GroupMergeTest(IdentityJudgingTestBase):
    def _event(self, candidate_id: str, text: str) -> AnalysisCandidate:
        return _candidate(
            candidate_id=candidate_id,
            candidate_type=EVENT,
            payload={"event": text},
        )

    def test_same_across_two_groups_merges_into_the_older_group(self) -> None:
        # 그룹 id를 결정적으로 배정한다 — 첫 그룹(생존)이 ``cig:b``, 둘째(흡수)가
        # ``cig:a``라 목록 정렬에서 **흡수된 껍데기가 먼저** 온다. 소속 판정이
        # closed 를 제외하는지를 정렬 운이 아니라 잠그기 위해서다.
        ids = iter(("cig:b", "cig:a"))
        self.groups = CandidateIdentityGroupService(
            InMemoryCandidateIdentityGroupRepository(),
            clock=self.clock,
            id_factory=lambda: next(ids),
        )
        e1 = self._event("cand-e1", "폭풍의 밤")
        e2 = self._event("cand-e2", "폭풍의 밤 지나고")
        e3 = self._event("cand-e3", "새로운 조우")
        e4 = self._event("cand-e4", "조우의 여운")
        self._store(e1, e2, e3, e4)
        retriever = _ScriptedRetriever(
            {"cand-e1": ("cand-e2",), "cand-e3": ("cand-e4",)}
        )
        judge = _ScriptedJudge(
            {
                _pair("cand-e1", "cand-e2"): IdentityJudgement(IdentityRelationVerdict.SAME, "같은 사건"),
                _pair("cand-e3", "cand-e4"): IdentityJudgement(IdentityRelationVerdict.SAME, "같은 사건"),
            }
        )
        service = self._service(judge=judge, retriever=retriever)
        self._judge_candidate(service, candidate_id="cand-e1")
        self.clock.advance()  # created_at 동률 방지 — 생존 그룹이 확실히 먼저 생긴다
        self._judge_candidate(service, candidate_id="cand-e3")
        group1, group2 = sorted(
            self.groups.list_groups("p1"), key=lambda g: g.created_at
        )
        self.assertEqual(group1.status, IdentityGroupStatus.OPEN)
        self.assertEqual(group2.status, IdentityGroupStatus.OPEN)
        self.assertNotEqual(group1.group_id, group2.group_id)

        # 같은 사건 판정이 두 그룹을 잇는다 — 오래된 그룹이 살아남는다.
        retriever._selection["cand-e1"] = ("cand-e3",)
        judge._table[_pair("cand-e1", "cand-e3")] = IdentityJudgement(
            IdentityRelationVerdict.SAME, "두 사건은 같은 사건"
        )
        result = self._judge_candidate(service, candidate_id="cand-e1")

        self.assertEqual(result.group_id, group1.group_id)
        self.assertEqual(group1.status, IdentityGroupStatus.OPEN)
        self.assertEqual(
            tuple(
                m.candidate_id
                for m in self.groups.list_members("p1", group1.group_id)
            ),
            ("cand-e1", "cand-e2", "cand-e3", "cand-e4"),
        )
        refreshed2 = [
            g for g in self.groups.list_groups("p1") if g.group_id == group2.group_id
        ][0]
        self.assertEqual(refreshed2.status, IdentityGroupStatus.CLOSED)

        # 흡수된 closed 껍데기는 이후 소속 판정에서 보이지 않는다 — 같은
        # 그룹에 이미 있으므로 새 그룹은 생기지 않는다.
        retriever._selection["cand-e4"] = ("cand-e2",)
        judge._table[_pair("cand-e2", "cand-e4")] = IdentityJudgement(
            IdentityRelationVerdict.SAME, "여전히 같은 사건"
        )
        after = self._judge_candidate(service, candidate_id="cand-e4")
        self.assertEqual(after.group_id, group1.group_id)
        open_groups = [
            g
            for g in self.groups.list_groups("p1")
            if g.status is IdentityGroupStatus.OPEN
        ]
        self.assertEqual(len(open_groups), 1)


class OpenQuestionNotJudgedTest(IdentityJudgingTestBase):
    """판정 비용 브리프 B(2026-12-06): 떡밥은 판정하지 않는다.

    under — 떡밥을 다시 판정에 태우면 ``_ScriptedJudge({})`` 가 KeyError 로 실패한다.
    over — 사건까지 끄면 사건 셀이, 회수 연결까지 끄면 그 셀이 실패한다."""

    def test_open_questions_are_not_shortlisted_even_when_the_retriever_picks_them(self) -> None:
        q1 = _candidate(candidate_id="cand-q1", candidate_type=QUESTION,
                        payload={"question": "게이트의 정체는?"})
        q2 = _candidate(candidate_id="cand-q2", candidate_type=QUESTION,
                        payload={"question": "게이트의 정체는?"})
        self._store(q1, q2)
        retriever = _ScriptedRetriever({"cand-q1": ("cand-q2",)})

        result = self._judge_candidate(
            self._service(judge=_ScriptedJudge({}), retriever=retriever),
            candidate_id="cand-q1")

        self.assertEqual(result.shortlisted_candidate_ids, ())
        self.assertEqual(self.groups.list_relations("p1"), ())

    def test_events_are_still_judged(self) -> None:
        self._store(_candidate(candidate_id="cand-e1"), _candidate(candidate_id="cand-e2"))
        judge = _ScriptedJudge({_pair("cand-e1", "cand-e2"): IdentityJudgement(
            IdentityRelationVerdict.SAME, "같은 사건")})

        self._judge_candidate(self._service(judge=judge), candidate_id="cand-e1")

        self.assertEqual(judge.calls, [_pair("cand-e1", "cand-e2")])

    def test_resolution_links_still_group_an_answer_with_its_question(self) -> None:
        q = _candidate(candidate_id="cand-q1", candidate_type=QUESTION,
                       payload={"question": "게이트의 정체는?"})
        a = _candidate(candidate_id="cand-q2", candidate_type=QUESTION,
                       payload={"question": "게이트의 정체는?", "answer": "차원문"})
        self._store(q, a)

        group = self._service().link_resolution(
            project_id="p1", answer_candidate_id="cand-q2", question_candidate_id="cand-q1")

        self.assertIsNotNone(group)
        self.assertEqual(
            sorted(m.candidate_id for m in self.groups.list_members("p1", group.group_id)),
            ["cand-q1", "cand-q2"])


class SameNameCharacterTest(IdentityJudgingTestBase):
    """동명이인 브리프 D1=A·D3=A(2026-12-06): 인물은 이름 키로 판정 없이 묶는다.

    under — 인물을 판정에 다시 태우면 ``_ScriptedJudge({})`` 가 KeyError 로,
    태그를 키에서 빼면 동명이인 셀이, 옛 different 를 존중하면 레거시 셀이 실패한다.
    over — 키 정규화를 빼면 표기 흔들림 셀이, 그룹마다 relation 하나 규칙을 깨면
    relation 수 셀이 실패한다."""

    @staticmethod
    def _person(candidate_id, name, tag=None):
        payload = {"name": name, "observation": candidate_id}
        if tag is not None:
            payload["homonym_tag"] = tag
        return _candidate(candidate_id=candidate_id, candidate_type=CHARACTER,
                          payload=payload)

    def test_same_name_groups_without_calling_the_judge(self) -> None:
        self._store(self._person("cand-a", "Ariel"), self._person("cand-b", " ariel "),
                    self._person("cand-c", "에리엘"))

        result = self._judge_candidate(
            self._service(judge=_ScriptedJudge({})), candidate_id="cand-a")

        self.assertEqual(result.shortlisted_candidate_ids, ("cand-b",))
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(result.group_id, group.group_id)
        (relation,) = self.groups.list_relations("p1")
        self.assertEqual(relation.verdict, IdentityRelationVerdict.SAME)
        self.assertEqual(relation.source, "same_name")
        self.assertEqual(relation.group_id, group.group_id)

    def test_no_judge_and_no_budget_are_needed(self) -> None:
        self._store(self._person("cand-a", "Ariel"), self._person("cand-b", "Ariel"))

        result = self._judge_candidate(
            self._service(), candidate_id="cand-a", budget=JudgingBudget(0))

        self.assertEqual(result.judged_pair_ids, (_pair("cand-a", "cand-b"),))
        self.assertEqual(len(self.groups.list_groups("p1")), 1)

    def test_homonym_tag_separates_and_normalizes(self) -> None:
        self._store(
            self._person("cand-a", "Ariel", "형사"),
            self._person("cand-b", "Ariel"),
            self._person("cand-c", "ariel", " 형 사 "),
        )

        result = self._judge_candidate(self._service(), candidate_id="cand-a")

        self.assertEqual(result.shortlisted_candidate_ids, ("cand-c",))
        untagged = self._judge_candidate(self._service(), candidate_id="cand-b")
        self.assertEqual(untagged.shortlisted_candidate_ids, ())
        self.assertIsNone(untagged.group_id)

    def test_legacy_different_relation_no_longer_splits_or_contradicts(self) -> None:
        # 둘뿐이다 — 셋째가 있으면 그것을 거쳐 묶여 이 셀이 공허해진다(변이 #68).
        self._store(self._person("cand-a", "Ariel"), self._person("cand-b", "Ariel"))
        self.groups.record_relation(
            project_id="p1", candidate_type=CHARACTER,
            left_candidate_id="cand-a", right_candidate_id="cand-b",
            verdict=IdentityRelationVerdict.DIFFERENT,
            rationale="이 규칙 이전 판정", source="identity_judge", group_id=None)

        result = self._judge_candidate(self._service(), candidate_id="cand-a")

        (group,) = self.groups.list_groups("p1")
        self.assertEqual(group.status, IdentityGroupStatus.OPEN)
        self.assertEqual(
            sorted(m.candidate_id for m in self.groups.list_members("p1", group.group_id)),
            ["cand-a", "cand-b"],
        )
        self.assertEqual(result.reused_pair_ids, (_pair("cand-a", "cand-b"),))

    def test_one_new_relation_per_group(self) -> None:
        ids = ("cand-a", "cand-b", "cand-c", "cand-d")
        self._store(*(self._person(i, "Ariel") for i in ids))
        service = self._service()

        for candidate_id in ids:
            self._judge_candidate(service, candidate_id=candidate_id)

        # 첫 focal 이 b·c·d 를 차례로 잇고(3행), 뒤 focal 은 모두 이미 같은
        # 그룹이라 새 행이 없다 — 성분 하나에 relation 은 n-1 이다(n² 아님).
        self.assertEqual(len(self.groups.list_relations("p1")), 3)
        (group,) = self.groups.list_groups("p1")
        self.assertEqual(len(self.groups.list_members("p1", group.group_id)), 4)


if __name__ == "__main__":
    unittest.main()
