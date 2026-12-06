"""Live MongoDB: 프로젝트 목록 질의가 남의 문서를 읽지 않는다(v1.9.8).

목록 질의는 ``project_id``(또는 ``owner_id``·``draft_id``)로 거르고 ``_id`` 등으로
정렬한다. 정렬 키가 인덱스에 없으면 플래너는 정렬을 피하려고 ``_id`` 인덱스를
처음부터 끝까지 훑는다 — 다른 사용자의 문서까지 읽어서 사용자 수에 비례해
느려진다. 600화 코퍼스 복제본에서 실측했다(검토함 후보 4,100건을 돌려주려 6,736건
판독, 원고 버전은 원고마다 컬렉션 전체 판독).

각 셀은 저장소 메서드가 **실제로 보낸** find 명령을 command listener 로 잡아
같은 명령을 explain 한다:

- under-strict: 인덱스가 빠지면 판독 문서 수가 반환 수를 넘거나(``_id`` 인덱스
  전체 스캔·COLLSCAN) 메모리 SORT 단계가 생겨 실패한다.
- over-strict: 반환 문서 수가 대상 프로젝트 문서 수와 같아야 한다 — 인덱스를
  맞추려다 필터를 바꿔 결과가 줄거나 늘면 실패한다.

MongoDB 가 없으면 skip 한다(다른 live Mongo 테스트와 같은 규칙).
"""

import os
import unittest
import uuid

try:
    from pymongo import MongoClient, monitoring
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
    from services.application.app.context_search.gate_findings_mongo import (
        MongoGateFindingRepository,
    )
    from services.application.app.core_sot.mongo_repository import (
        MongoCoreSotRepository,
    )
    from services.application.app.memory.mongo_repository import (
        MongoMemoryRepository,
    )

    _PYMONGO_AVAILABLE = True
except ImportError:
    _PYMONGO_AVAILABLE = False
    monitoring = None

_MONGO_URI = os.environ.get(
    "CORE_SOT_TEST_MONGO_URI", "mongodb://localhost:27020/?replicaSet=rs-test"
)

TARGET = "project-target"
TARGET_DOCS = 3
FOREIGN_DOCS = 40
_UNIQUE_FIELDS = (
    "idempotency_key", "task_id", "logical_key", "source_candidate_id", "candidate_id",
    "left_candidate_id", "right_candidate_id",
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


_MONGO_AVAILABLE = _probe_mongo()


if _PYMONGO_AVAILABLE:
    class _FindRecorder(monitoring.CommandListener):
        def __init__(self) -> None:
            self.finds: list[dict] = []

        def started(self, event) -> None:
            if event.command_name == "find":
                self.finds.append(dict(event.command))

        def succeeded(self, event) -> None:
            pass

        def failed(self, event) -> None:
            pass


def _stages(plan: dict) -> list[str]:
    out = [plan.get("stage", "")]
    for key in ("inputStage", "queryPlan"):
        if key in plan:
            out += _stages(plan[key])
    for child in plan.get("inputStages", ()):
        out += _stages(child)
    return out


@unittest.skipUnless(_MONGO_AVAILABLE, "MongoDB test deployment is not reachable")
class ProjectListQueryPlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db_name = f"list_plans_{uuid.uuid4().hex[:12]}"
        self.recorder = _FindRecorder()
        self.client = MongoClient(_MONGO_URI, event_listeners=[self.recorder])
        self.db = self.client[self.db_name]

    def tearDown(self) -> None:
        self.client.drop_database(self.db_name)
        self.client.close()

    def _seed(self, collection: str, key: str, target_value: str, **extra) -> None:
        docs = [
            {"_id": f"t{i}", key: target_value, **extra}
            for i in range(TARGET_DOCS)
        ] + [
            # 다른 프로젝트 문서. _id 를 대상 앞뒤로 섞는다 — _id 순 스캔이면
            # 반드시 이 문서들을 지나간다.
            {"_id": f"{'a' if i % 2 else 'z'}{i:03d}",
             key: f"other-{i % 7}", **extra}
            for i in range(FOREIGN_DOCS)
        ]
        for doc in docs:
            # unique 인덱스(저장 요청·추출 요청·승격 링크)에 걸리지 않게 문서마다 다르게.
            for field in _UNIQUE_FIELDS:
                doc.setdefault(field, doc["_id"])
        self.db[collection].insert_many(docs)

    def _assert_scoped(
        self, collection: str, call, *, allow_project_sort: bool = False,
        expected: int = TARGET_DOCS,
    ) -> None:
        self.recorder.finds.clear()
        try:
            call()
        except Exception:  # noqa: BLE001 — 최소 문서라 도메인 변환이 실패해도 된다
            pass
        finds = [f for f in self.recorder.finds if f["find"] == collection]
        self.assertEqual(len(finds), 1, finds)
        command = {"find": collection, "filter": finds[0].get("filter", {})}
        for option in ("sort", "projection"):
            if finds[0].get(option):
                command[option] = finds[0][option]
        explain = self.db.command(
            {"explain": command, "verbosity": "executionStats"}
        )
        stats = explain["executionStats"]
        stages = _stages(explain["queryPlanner"]["winningPlan"])
        self.assertEqual(stats["nReturned"], expected, command)
        # 인덱스만 읽고 끝나는(covered) 질의는 문서를 0건 읽는다 — "넘지 않는다".
        self.assertLessEqual(
            stats["totalDocsExamined"], stats["nReturned"],
            f"{collection} reads other projects' documents: {stages}",
        )
        self.assertLessEqual(
            stats["totalKeysExamined"], stats["nReturned"] + 1,
            f"{collection} walks other projects' index keys: {stages}",
        )
        self.assertNotIn("COLLSCAN", stages)
        if not allow_project_sort:
            self.assertNotIn("SORT", stages, f"{collection} sorts in memory")

    def test_core_sot_lists(self) -> None:
        repo = MongoCoreSotRepository(
            self.client, db_name=self.db_name, use_transactions=False
        )
        self._seed("drafts", "project_id", TARGET, title="t", archived=False)
        self._seed("draft_versions", "draft_id", "draft-target",
                   project_id=TARGET, version_number=1)
        self._seed("projects", "owner_id", "owner-target", name="p",
                   archived=False)
        self._assert_scoped("drafts", lambda: repo.list_drafts(TARGET))
        self._assert_scoped(
            "draft_versions", lambda: repo.list_versions("draft-target")
        )
        self._assert_scoped(
            "projects", lambda: repo.list_projects_for_owner("owner-target")
        )

    def test_versions_for_many_drafts(self) -> None:
        repo = MongoCoreSotRepository(
            self.client, db_name=self.db_name, use_transactions=False
        )
        # 다른 원고의 버전(같은 프로젝트)도 섞는다 — $in 이 그 원고들만 읽어야 한다.
        self._seed("draft_versions", "draft_id", "draft-target",
                   project_id=TARGET, version_number=1)
        self._assert_scoped(
            "draft_versions",
            lambda: repo.list_versions_for_drafts(TARGET, ("draft-target",)),
        )

    def test_needs_review_candidates(self) -> None:
        repo = MongoAnalysisRepository(
            self.client, db_name=self.db_name, use_transactions=False
        )
        self._seed("analysis_candidates", "project_id", TARGET,
                   status="needs_review")
        self._assert_scoped(
            "analysis_candidates",
            lambda: repo.list_needs_review_candidates(TARGET),
        )

    def test_jobs_for_many_snapshots(self) -> None:
        repo = MongoAnalysisRepository(
            self.client, db_name=self.db_name, use_transactions=False
        )
        self._seed("analysis_jobs", "snapshot_id", "snapshot-target",
                   project_id=TARGET)
        self._assert_scoped(
            "analysis_jobs",
            lambda: repo.list_jobs_for_snapshots(TARGET, ("snapshot-target",)),
        )

    def test_promoted_ids_for_many_candidates(self) -> None:
        repo = MongoMemoryRepository(self.client, db_name=self.db_name)
        self._seed("memory_entries", "project_id", TARGET)
        self._assert_scoped(
            "memory_entries",
            lambda: repo.list_promoted_candidate_ids(TARGET, ("t0", "t1", "t2")),
        )
        # 내용: 물은 후보 중 승격된 것만 — 묻지 않은 승격 후보·없는 후보는 빠진다.
        self.assertEqual(
            repo.list_promoted_candidate_ids(TARGET, ("t0", "t2", "nope")),
            frozenset({"t0", "t2"}),
        )
        self.assertEqual(
            repo.list_promoted_candidate_ids("other-1", ("t0",)), frozenset()
        )

    def test_memories_by_ids(self) -> None:
        repo = MongoMemoryRepository(self.client, db_name=self.db_name)
        self._seed("memory_entries", "project_id", TARGET)
        self._assert_scoped(
            "memory_entries",
            lambda: repo.list_memories_by_ids(("t0", "t1", "t2")),
        )

    def test_project_members(self) -> None:
        repo = MongoCandidateIdentityGroupRepository(
            self.client, db_name=self.db_name
        )
        self._seed("candidate_identity_group_members", "project_id", TARGET,
                   candidate_type="character_observation", group_id="g")
        # 정렬(added_at)은 한 프로젝트의 멤버 안에서만 한다 — 남의 문서는 안 읽는다.
        self._assert_scoped(
            "candidate_identity_group_members",
            lambda: repo.list_project_members(TARGET),
            allow_project_sort=True,
        )

    def test_identity_groups(self) -> None:
        repo = MongoCandidateIdentityGroupRepository(
            self.client, db_name=self.db_name
        )
        self._seed("candidate_identity_groups", "project_id", TARGET,
                   candidate_type="character_observation", status="open")
        self._assert_scoped(
            "candidate_identity_groups", lambda: repo.list_groups(TARGET)
        )

    def test_open_review_queue(self) -> None:
        repo = MongoReviewQueueRepository(self.client, db_name=self.db_name)
        self._seed("review_queue", "project_id", TARGET, status="open")
        self._assert_scoped(
            "review_queue", lambda: repo.list_open_for_project(TARGET)
        )

    # --- v1.9.10 검토함 창 스캔 ------------------------------------------
    # 아래 셀은 프로젝트 문서 3건 중 일부만 묻는다. 맞는 인덱스가 없으면 같은
    # 프로젝트의 나머지 키까지 읽어 "키 판독 ≤ 반환 + 1" 에서 실패한다 —
    # 다른 프로젝트 문서만 피하는 것으로는 부족하다(창 스캔은 프로젝트 크기와
    # 무관해야 한다).

    def test_window_of_needs_review_candidates(self) -> None:
        repo = MongoAnalysisRepository(
            self.client, db_name=self.db_name, use_transactions=False
        )
        self._seed("analysis_candidates", "project_id", TARGET,
                   status="needs_review")
        self._assert_scoped(
            "analysis_candidates",
            lambda: repo.list_needs_review_after(TARGET, "t0", 10), expected=2,
        )
        # 개수용 id 는 인덱스만 읽는다(covered — 문서 판독 0).
        self._assert_scoped(
            "analysis_candidates",
            lambda: repo.list_needs_review_candidate_ids(TARGET),
        )
        self._assert_scoped(
            "analysis_candidates",
            lambda: repo.list_candidates_by_ids(TARGET, ("t1",)), expected=1,
        )
        self.assertEqual(
            repo.list_needs_review_candidate_ids(TARGET), ("t0", "t1", "t2")
        )

    def test_members_by_candidate_and_by_group(self) -> None:
        repo = MongoCandidateIdentityGroupRepository(
            self.client, db_name=self.db_name
        )
        self._seed("candidate_identity_group_members", "project_id", TARGET,
                   candidate_type="character_observation", group_id="g")
        self.db["candidate_identity_group_members"].update_one(
            {"_id": "t1"}, {"$set": {"group_id": "g1"}}
        )
        self._assert_scoped(
            "candidate_identity_group_members",
            lambda: repo.list_members_for_candidates(TARGET, ("t2",)),
            expected=1,
        )
        self._assert_scoped(
            "candidate_identity_group_members",
            lambda: repo.list_members_for_groups(TARGET, ("g1",)), expected=1,
        )

    def test_groups_by_ids(self) -> None:
        repo = MongoCandidateIdentityGroupRepository(
            self.client, db_name=self.db_name
        )
        self._seed("candidate_identity_groups", "project_id", TARGET,
                   candidate_type="character_observation", status="open")
        self._assert_scoped(
            "candidate_identity_groups",
            lambda: repo.list_groups_by_ids(TARGET, ("t1",)), expected=1,
        )

    def test_relations_touching(self) -> None:
        repo = MongoCandidateIdentityGroupRepository(
            self.client, db_name=self.db_name
        )
        self._seed("candidate_identity_relations", "project_id", TARGET,
                   candidate_type="character_observation", verdict="same")
        # 한 후보가 왼쪽 끝인 relation 하나, 오른쪽 끝인 relation 하나.
        relations = self.db["candidate_identity_relations"]
        relations.update_one({"_id": "t0"}, {"$set": {"left_candidate_id": "x"}})
        relations.update_one({"_id": "t1"}, {"$set": {"right_candidate_id": "x"}})
        self._assert_scoped(
            "candidate_identity_relations",
            lambda: repo.list_relations_touching(TARGET, ("x",)), expected=2,
        )

    def test_open_review_queue_for_candidates(self) -> None:
        repo = MongoReviewQueueRepository(self.client, db_name=self.db_name)
        self._seed("review_queue", "project_id", TARGET, status="open")
        self._assert_scoped(
            "review_queue",
            lambda: repo.list_open_for_candidates(TARGET, ("t1",)), expected=1,
        )

    def test_project_memory(self) -> None:
        repo = MongoMemoryRepository(self.client, db_name=self.db_name)
        self._seed("memory_entries", "project_id", TARGET)
        self._assert_scoped(
            "memory_entries", lambda: repo.list_memories_for_project(TARGET)
        )

    def test_open_gate_findings(self) -> None:
        repo = MongoGateFindingRepository(self.client, db_name=self.db_name)
        self._seed("gate_findings", "project_id", TARGET, status="open")
        self._assert_scoped("gate_findings", lambda: repo.list_open(TARGET))


if __name__ == "__main__":
    unittest.main()
