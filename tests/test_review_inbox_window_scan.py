"""검토함 창 스캔(SoT v1.9.10, 설계 B1) = 전체 계산(v1.9.9 A)과 같은 답.

B1 ``ReviewInboxService.list_page`` 는 커서 뒤 후보를 조금씩 읽고 관련 그룹만
계산한다. A ``_list_page_full`` 은 프로젝트 전체를 읽어 계산한다 — 이 파일은
A 를 정답(oracle)으로 두고, 무작위 고정 시드로 만든 검토함에서 두 결과가 같은지
본다. 시드에는 정답이 갈리기 쉬운 경우를 일부러 넣는다:

- 한 후보가 여러 그룹에 속함(오래된 그룹 우선 배정, created_at 동률은 group_id).
- 닫힌 그룹, 가시 멤버가 하나뿐인 그룹, 검토함을 떠난(거절·대체·승격) 멤버.
- 그룹 키가 앞 그룹에 배정된 멤버 때문에 뒤로 밀리는 경우.
- 이름 교정 사슬(``supersedes_candidate_id``)의 조상 id 로 기록된 relation.

양방향:
- under-strict: B1 이 그룹을 쪼개거나 앞 페이지 그룹을 다시 내거나, 배정·근거
  규칙을 A 와 다르게 적용하면 어느 시드·limit 에서든 페이지가 달라져 실패한다.
- over-strict: 반대로 B1 이 과하게 걸러(가시 후보를 빠뜨려) 결과가 줄어도
  같은 비교에서 실패한다. 단건(``get_item``)·개수(``count``)도 A 와 맞춘다.

Mongo 가 있으면 같은 비교를 Mongo 저장소로 한 번 더 돈다 — 새 일괄 조회
($in·$or)가 in-memory 와 같은 행을 돌려주는지 본다.
"""

import dataclasses
import os
import random
import unittest
import uuid
from datetime import UTC, datetime, timedelta

from services.application.app.analysis.compare import CompareAction
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityGroupStatus,
    IdentityRelationVerdict,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.models import (
    AnalysisCandidateStatus,
    AnalysisCandidateType,
)
from services.application.app.analysis.review_inbox import (
    ReviewInboxNotFound,
    ReviewInboxService,
)
from services.application.app.analysis.review_queue import (
    InMemoryReviewQueueRepository,
    ReviewQueueService,
)
from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from tests.test_review_inbox_identity_groups import _seed_candidate

CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
LIMITS = (1, 2, 3, 7, 50)


class _Clock:
    """분 단위로 전진. ``hold`` 면 같은 시각을 한 번 더 — created_at 동률."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self) -> None:
        self.now += timedelta(minutes=1)


class _Memory:
    """검토함이 쓰는 두 메서드만 — 승격 집합을 시드가 정한다."""

    def __init__(self) -> None:
        self.promoted: set[str] = set()

    def promoted_candidate_ids(self, project_id, candidate_ids):
        return frozenset(cid for cid in candidate_ids if cid in self.promoted)

    def memories_by_id(self, *, project_id, memory_ids):
        return {}


def _seed_inbox(rng, analysis_repo, analysis, groups, queue, memory, clock,
                project_id, *, size):
    candidates = [
        _seed_candidate(analysis, project_id=project_id,
                        logical_key=f"c{index}-{uuid.uuid4().hex[:6]}",
                        payload={"name": f"인물{index % 7}", "observation": str(index)})
        for index in range(size)
    ]
    # 상태: 대부분 needs_review, 일부 거절·대체(=검토함 밖).
    status = {}
    for candidate in candidates:
        roll = rng.random()
        status[candidate.id] = (
            AnalysisCandidateStatus.REJECTED if roll < 0.1
            else AnalysisCandidateStatus.SUPERSEDED if roll < 0.25
            else AnalysisCandidateStatus.NEEDS_REVIEW
        )
    reviewable = [c for c in candidates if status[c.id] is AnalysisCandidateStatus.NEEDS_REVIEW]
    superseded = [c for c in candidates if status[c.id] is AnalysisCandidateStatus.SUPERSEDED]
    memory.promoted.update(c.id for c in rng.sample(reviewable, len(reviewable) // 10))
    # 이름 교정 사슬: 가시 후보 ← 대체 후보 ← 대체 후보(깊이 1~2). 조상은 한 번만.
    supersedes = {}
    pool = list(superseded)
    rng.shuffle(pool)
    for successor in rng.sample(reviewable, min(len(reviewable) // 4, len(pool))):
        if not pool:
            break
        parent = pool.pop()
        supersedes[successor.id] = parent.id
        if pool and rng.random() < 0.4:
            supersedes[parent.id] = pool.pop().id
    for candidate in candidates:
        changed = dataclasses.replace(
            candidate, status=status[candidate.id],
            supersedes_candidate_id=supersedes.get(candidate.id),
        )
        if changed != candidate:
            analysis_repo.update_candidate(changed)
    # 그룹: 겹치는 멤버십, 닫힌 그룹, 동률 created_at.
    group_ids = []
    for _ in range(max(2, size // 5)):
        group = groups.create_group(project_id, CHARACTER)
        for member in rng.sample(candidates, rng.randint(1, 6)):
            groups.add_member(project_id=project_id, group_id=group.group_id,
                              candidate_id=member.id, candidate_type=CHARACTER)
        if rng.random() < 0.2:
            groups.set_group_status(project_id, group.group_id,
                                    IdentityGroupStatus.CLOSED)
        group_ids.append(group.group_id)
        if rng.random() < 0.7:
            clock.advance()
    # relation: 아무 두 후보(조상 포함), SAME 이 다수. 근거 문장은 고유.
    for index in range(size):
        left, right = rng.sample(candidates, 2)
        groups.record_relation(
            project_id, CHARACTER, left.id, right.id,
            verdict=(IdentityRelationVerdict.SAME if rng.random() < 0.7
                     else IdentityRelationVerdict.DIFFERENT),
            rationale=f"근거 {index}", source="identity_judge",
        )
        if rng.random() < 0.5:
            clock.advance()
    for index, candidate in enumerate(rng.sample(candidates, size // 6)):
        queue.enqueue(project_id=project_id, job_id=f"job-{index}",
                      candidate_id=candidate.id, candidate_type=CHARACTER,
                      action=CompareAction.CONFLICT, matched_memory_id=None,
                      rationale="충돌")
    return candidates


class _OracleCases:
    """저장소 묶음을 만드는 ``_repos`` 만 하위 클래스가 정한다."""

    SEEDS: tuple[int, ...] = ()
    SIZE = 40

    def _repos(self):
        raise NotImplementedError

    def _inbox(self, seed):
        analysis_repo, groups_repo, queue_repo = self._repos()
        clock = _Clock()
        analysis = AnalysisService(analysis_repo)
        groups = CandidateIdentityGroupService(groups_repo, clock=clock)
        queue = ReviewQueueService(queue_repo)
        memory = _Memory()
        project_id = f"project-{seed}"
        candidates = _seed_inbox(
            random.Random(seed), analysis_repo, analysis, groups, queue,
            memory, clock, project_id, size=self.SIZE,
        )
        inbox = ReviewInboxService(analysis_service=analysis,
                                   memory_service=memory, review_queue=queue,
                                   identity_groups=groups)
        return inbox, project_id, candidates

    def test_every_page_matches_the_full_computation(self):
        for seed in self.SEEDS:
            inbox, project_id, _candidates = self._inbox(seed)
            whole = inbox.list_items(project_id=project_id)
            self.assertTrue(whole, "seed produced an empty inbox")
            self.assertTrue(
                any(item.identity_group for item in whole),
                "seed produced no groups",
            )
            for limit in LIMITS:
                with self.subTest(seed=seed, limit=limit):
                    cursor, walked = None, []
                    while True:
                        window = inbox.list_page(
                            project_id=project_id, limit=limit, after=cursor
                        )
                        oracle = inbox._list_page_full(
                            project_id=project_id, limit=limit, after=cursor
                        )
                        self.assertEqual(window, oracle)
                        walked.extend(window.items)
                        cursor = window.next_cursor
                        if cursor is None:
                            break
                    # 끝까지 넘기면 검토함 전부가 정확히 한 번씩, 전체 목록과
                    # 같은 값으로 나온다. 순서는 전체 목록과 다를 수 있다 — 그룹의
                    # 뒤 멤버는 그룹 첫 멤버의 페이지에 실린다(A 와 같다).
                    by_id = {item.candidate.id: item for item in walked}
                    self.assertEqual(len(by_id), len(walked), "pages overlap")
                    self.assertEqual(
                        by_id, {item.candidate.id: item for item in whole}
                    )

    def test_any_cursor_matches_the_full_computation(self):
        # 커서는 화면이 들고 있다가 보내는 값이다 — 그 사이 검토로 사라진
        # 후보·임의 문자열이어도 두 계산은 같은 다음 페이지를 낸다.
        for seed in self.SEEDS[:3]:
            inbox, project_id, candidates = self._inbox(seed)
            cursors = sorted(c.id for c in candidates) + ["", "~"]
            for cursor in cursors:
                with self.subTest(seed=seed, after=cursor):
                    self.assertEqual(
                        inbox.list_page(project_id=project_id, limit=3, after=cursor),
                        inbox._list_page_full(
                            project_id=project_id, limit=3, after=cursor
                        ),
                    )

    def test_detail_and_count_match_the_full_computation(self):
        for seed in self.SEEDS[:3]:
            inbox, project_id, candidates = self._inbox(seed)
            whole = {item.candidate.id: item
                     for item in inbox.list_items(project_id=project_id)}
            self.assertEqual(inbox.count(project_id=project_id), len(whole))
            for candidate in candidates:
                with self.subTest(seed=seed, candidate=candidate.id):
                    if candidate.id in whole:
                        self.assertEqual(
                            inbox.get_item(project_id=project_id,
                                           candidate_id=candidate.id),
                            whole[candidate.id],
                        )
                    else:
                        with self.assertRaises(ReviewInboxNotFound):
                            inbox.get_item(project_id=project_id,
                                           candidate_id=candidate.id)


class InMemoryWindowScanTest(_OracleCases, unittest.TestCase):
    SEEDS = tuple(range(30))

    def _repos(self):
        return (InMemoryAnalysisRepository(),
                InMemoryCandidateIdentityGroupRepository(),
                InMemoryReviewQueueRepository())


try:
    from pymongo import MongoClient
    from pymongo.errors import ConnectionFailure, PyMongoError

    from services.application.app.analysis.identity_groups_mongo import (
        MongoCandidateIdentityGroupRepository,
    )
    from services.application.app.analysis.mongo_repository import (
        MongoAnalysisRepository,
    )
    from services.application.app.analysis.review_queue_mongo_repository import (
        MongoReviewQueueRepository,
    )

    _PYMONGO_AVAILABLE = True
except ImportError:
    _PYMONGO_AVAILABLE = False

_MONGO_URI = os.environ.get(
    "CORE_SOT_TEST_MONGO_URI", "mongodb://localhost:27020/?replicaSet=rs-test"
)


def _probe_mongo() -> bool:
    if not _PYMONGO_AVAILABLE:
        return False
    try:
        client = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        client.admin.command("ping")
    except (ConnectionFailure, PyMongoError):
        return False
    client.close()
    return True


@unittest.skipUnless(_probe_mongo(), "MongoDB not available")
class MongoWindowScanTest(_OracleCases, unittest.TestCase):
    SEEDS = (0, 1, 2, 3)

    def setUp(self):
        self.client = MongoClient(_MONGO_URI)
        self.db_name = f"inbox_window_{uuid.uuid4().hex[:10]}"

    def tearDown(self):
        self.client.drop_database(self.db_name)
        self.client.close()

    def _repos(self):
        queue = MongoReviewQueueRepository(self.client, db_name=self.db_name)
        return (
            MongoAnalysisRepository(self.client, db_name=self.db_name,
                                    use_transactions=False),
            MongoCandidateIdentityGroupRepository(self.client, db_name=self.db_name),
            queue,
        )


if __name__ == "__main__":
    unittest.main()
