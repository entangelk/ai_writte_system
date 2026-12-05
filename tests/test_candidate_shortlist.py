"""event/open_question shortlist 어댑터 — 벡터 이웃을 pool 안에서 고른다.

Slice 1 이 `CandidateShortlistRetriever` seam 을 열면서 *"주입되지 않으면 이 타입의
shortlist 는 비게 된다(no-op)"* 로 계약했는데 조립부가 그것을 넘긴 적이 없어
**event/open_question 은 그룹으로 묶인 적이 없다.** 이 파일이 그 빈 칸을 채우는
어댑터를 잠근다. 잠그는 계약:

1. 벡터 이웃 **순서를 보존**해 pool 안의 후보만 돌려준다.
2. focal 자신은 자기 벡터가 색인돼 있어 거의 항상 1등으로 돌아온다 — **제외한다.**
3. pool 밖 hit(다른 타입·이미 전이된 후보·낡은 벡터)는 **버린다.**
4. pool 이 비면 embedding·질의를 **사지 않는다**(비교 대상이 없는데 돈을 쓰지 않는다).
5. 상한 K 는 의미적 컷오프가 아니라 팬아웃 예산이다 — 넘치면 앞에서 자른다.
6. **K < 1 은 조립에서 거절한다** — 루프가 담고 나서 상한을 보므로 `limit=0` 이
   "아무도 안 데려온다"가 아니라 **한 명을 데려온다**(독립 검증 2026-09-09 비차단 ①).

양방향:
- under — focal 제외를 지우면 2가, pool 필터를 지우면 3이, 상한을 지우면 5가
  재실패한다.
- over — pool 이 빌 때 그래도 질의하면 4가, 이웃 순서를 정렬로 바꾸면 1이, 유효한
  `limit=1` 까지 거절하면 6이 실패한다.
"""

import unittest

from services.application.app.analysis.candidate_shortlist import (
    DEFAULT_CANDIDATE_SHORTLIST_LIMIT,
    EVENT_CANDIDATE_SHORTLIST_LIMIT,
    VectorCandidateShortlistRetriever,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.indexing.models import (
    CandidateIndexRecord,
    IndexRecordKind,
)


EVENT = AnalysisCandidateType.EVENT_OBSERVATION
QUESTION = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION


class _CountingEmbeddings:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def embed(self, text: str) -> tuple[float, ...]:
        self.calls.append(text)
        return (1.0, 0.0)


class _ScriptedVectorIndex:
    """질의 결과를 대본대로 돌려주고 호출을 기록한다."""

    def __init__(self, candidate_ids: tuple[str, ...]) -> None:
        self._candidate_ids = candidate_ids
        self.calls: list[dict] = []

    def query_similar(self, *, project_id, candidate_type, vector, limit):
        self.calls.append(
            {"project_id": project_id, "candidate_type": candidate_type,
             "limit": limit}
        )
        return tuple(
            CandidateIndexRecord(
                id=f"rec-{candidate_id}",
                kind=IndexRecordKind.CANDIDATE,
                project_id=project_id,
                candidate_id=candidate_id,
                candidate_type=candidate_type,
                status="needs_review",
                text=f"text-{candidate_id}",
                vector=(1.0, 0.0),
            )
            for candidate_id in self._candidate_ids
        )


def _candidate(candidate_id: str, *, candidate_type=EVENT) -> AnalysisCandidate:
    return AnalysisCandidate(
        id=candidate_id,
        project_id="p1",
        job_id="job-1",
        task_id="task-1",
        candidate_type=candidate_type,
        action=AnalysisCandidateAction.CREATE,
        status=AnalysisCandidateStatus.NEEDS_REVIEW,
        provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.5,
        source_ref_ids=("source-ref-1",),
        payload=(
            {"event": f"happening {candidate_id}"} if candidate_type is EVENT
            else {"question": f"why {candidate_id}?"}
        ),
    )


def _retriever(index, embeddings, *, limit=DEFAULT_CANDIDATE_SHORTLIST_LIMIT):
    return VectorCandidateShortlistRetriever(
        embeddings=embeddings, vector_index=index, limit=limit
    )


class ShortlistAdapterTest(unittest.TestCase):
    def test_preserves_vector_neighbour_order(self):
        """1: 관련도 순서가 곧 shortlist 순서다 — 정렬로 바꾸면 실패한다.
        (K≥2 가 필요해 떡밥으로 본다 — 사건은 v1.9.5 부터 이웃 하나뿐이다.)"""
        focal = _candidate("c-focal", candidate_type=QUESTION)
        pool = (_candidate("c-b", candidate_type=QUESTION),
                _candidate("c-a", candidate_type=QUESTION))
        index = _ScriptedVectorIndex(("c-b", "c-a"))
        got = _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=focal, pool=pool
        )
        self.assertEqual([c.id for c in got], ["c-b", "c-a"])

    def test_focal_itself_is_never_shortlisted(self):
        """2: focal 자신의 벡터가 1등으로 돌아와도 제외한다."""
        focal = _candidate("c-focal")
        pool = (_candidate("c-focal"), _candidate("c-b"))
        index = _ScriptedVectorIndex(("c-focal", "c-b"))
        got = _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=focal, pool=pool
        )
        self.assertEqual([c.id for c in got], ["c-b"])

    def test_hits_outside_the_pool_are_dropped(self):
        """3: over-strict 가드 — 낡은 벡터·전이된 후보를 데려오면 안 된다.

        pool 은 서비스가 이미 같은 project/type·``needs_review``·자기 제외로 거른
        것이다. 벡터는 그 진실보다 늦을 수 있다(재색인 드레인 전).
        """
        focal = _candidate("c-focal")
        pool = (_candidate("c-b"),)
        index = _ScriptedVectorIndex(("c-stale", "c-b", "c-gone"))
        got = _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=focal, pool=pool
        )
        self.assertEqual([c.id for c in got], ["c-b"])

    def test_empty_pool_buys_no_embedding_and_no_query(self):
        """4: 비교 대상이 없으면 embedding 도 질의도 사지 않는다."""
        embeddings = _CountingEmbeddings()
        index = _ScriptedVectorIndex(("c-b",))
        got = _retriever(index, embeddings).shortlist(
            project_id="p1", candidate=_candidate("c-focal"), pool=()
        )
        self.assertEqual(got, ())
        self.assertEqual(embeddings.calls, [])
        self.assertEqual(index.calls, [])

    def test_limit_caps_the_shortlist_and_asks_for_one_spare(self):
        """5: K 를 넘으면 앞에서 자른다. 질의는 focal 자리만큼 하나 더 받는다."""
        focal = _candidate("c-focal", candidate_type=QUESTION)
        pool = tuple(_candidate(f"c-{i}", candidate_type=QUESTION) for i in range(5))
        index = _ScriptedVectorIndex(tuple(f"c-{i}" for i in range(5)))
        got = _retriever(index, _CountingEmbeddings(), limit=2).shortlist(
            project_id="p1", candidate=focal, pool=pool
        )
        self.assertEqual([c.id for c in got], ["c-0", "c-1"])
        self.assertEqual(index.calls[0]["limit"], 3)

    def test_queries_the_focal_candidate_type_only(self):
        """타입 격리는 벡터 질의 인자로 간다 — 서비스 필터에만 기대지 않는다."""
        index = _ScriptedVectorIndex(())
        _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=_candidate("c-focal"), pool=(_candidate("c-b"),)
        )
        self.assertEqual(index.calls[0]["candidate_type"], EVENT.value)
        self.assertEqual(index.calls[0]["project_id"], "p1")


    def test_a_limit_below_one_is_rejected_at_assembly(self):
        """6 under-strict: `limit=0` 은 조용히 한 명을 데려왔다 — 이제 거절한다.

        조용히 1로 올리지 않는 이유는 이 값이 **조립 시점의 설정**이기 때문이다. 잘못
        적혔으면 기동에서 알아야 하고, 뒤늦게 판정 팬아웃으로 드러나면 원인이 멀다.
        """
        for bad in (0, -1):
            with self.subTest(limit=bad):
                with self.assertRaises(ValueError):
                    _retriever(_ScriptedVectorIndex(()), _CountingEmbeddings(), limit=bad)

    def test_a_limit_of_one_is_still_valid(self):
        """6 over-strict: 경계를 조이다 유효한 최솟값까지 막으면 실패한다."""
        focal = _candidate("c-focal")
        pool = (_candidate("c-a"), _candidate("c-b"))
        index = _ScriptedVectorIndex(("c-a", "c-b"))
        got = _retriever(index, _CountingEmbeddings(), limit=1).shortlist(
            project_id="p1", candidate=focal, pool=pool
        )
        self.assertEqual([c.id for c in got], ["c-a"])


class EventFanOutTest(unittest.TestCase):
    """SoT v1.9.5: 사건은 가장 가까운 이웃 하나만 판정받는다.

    실연재 코퍼스 11화에서 사건 판정 76쌍 중 same 은 1쌍 — 판정 시간의 상당 부분이
    "다른 사건" 확인에 쓰였다.
    - under-strict: 사건 상한을 지우면 이웃 5개가 돌아와 첫 셀이 실패한다.
    - over-strict: 상한을 타입 구분 없이 걸면 떡밥이 1개로 줄어 둘째 셀이 실패한다.
    """

    def _five(self, candidate_type):
        focal = _candidate("c-focal", candidate_type=candidate_type)
        pool = tuple(_candidate(f"c-{i}", candidate_type=candidate_type) for i in range(5))
        index = _ScriptedVectorIndex(tuple(f"c-{i}" for i in range(5)))
        return index, focal, pool

    def test_an_event_gets_only_its_nearest_neighbour(self):
        self.assertEqual(EVENT_CANDIDATE_SHORTLIST_LIMIT, 1)
        index, focal, pool = self._five(EVENT)
        got = _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=focal, pool=pool)
        self.assertEqual([c.id for c in got], ["c-0"])
        self.assertEqual(index.calls[0]["limit"], 2)

    def test_open_questions_keep_the_full_fan_out(self):
        index, focal, pool = self._five(QUESTION)
        got = _retriever(index, _CountingEmbeddings()).shortlist(
            project_id="p1", candidate=focal, pool=pool)
        self.assertEqual(len(got), DEFAULT_CANDIDATE_SHORTLIST_LIMIT)


class ShortlistWiringTest(unittest.TestCase):
    def test_builder_is_none_without_vector_infrastructure(self):
        """벡터 다리가 없는 배포는 종전 no-op 그대로다 — 회귀를 만들지 않는다."""
        import os
        from unittest import mock

        from services.application.app.main import (
            _build_candidate_shortlist_retriever,
        )

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_build_candidate_shortlist_retriever())
        with mock.patch.dict(
            os.environ, {"CHROMA_HOST": "chroma"}, clear=True
        ):
            # embedding 서비스가 없으면 fake 차원이 실 collection 과 안 맞는다.
            self.assertIsNone(_build_candidate_shortlist_retriever())


if __name__ == "__main__":
    unittest.main()
