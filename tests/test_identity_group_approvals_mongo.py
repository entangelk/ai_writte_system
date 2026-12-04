"""정체성 그룹 승인 진행 저장(Slice 5) — Mongo 어댑터 round-trip.

선례(``test_identity_groups_mongo.py``)를 따르는 fake-collection round-trip이
표준 suite에서 ``_doc``↔모델 필드 드리프트를 잡고, test-mongo(rs-test)가 있으면
실 Mongo round-trip이 같은 계약을 잰다.
"""

from __future__ import annotations

import os
import unittest
import uuid
from datetime import UTC, datetime

try:
    from pymongo import MongoClient
    from pymongo.errors import ConnectionFailure, PyMongoError

    from services.application.app.analysis.identity_group_approvals_mongo import (
        MongoCandidateIdentityGroupApprovalRepository,
    )

    _PYMONGO_AVAILABLE = True
except ImportError:  # pragma: no cover - test shell without pymongo
    MongoClient = None
    ConnectionFailure = PyMongoError = Exception
    MongoCandidateIdentityGroupApprovalRepository = None
    _PYMONGO_AVAILABLE = False

from services.application.app.analysis.identity_group_approvals import (
    CandidateIdentityGroupApproval,
    CandidateIdentityGroupApprovalService,
    GroupApprovalJobResult,
    GroupApprovalJobStatus,
    GroupApprovalStep,
    GroupApprovalStepStatus,
)

_MONGO_URI = os.environ.get(
    "CORE_SOT_TEST_MONGO_URI", "mongodb://localhost:27020/?replicaSet=rs-test"
)


class _Collection:
    def __init__(self):
        self.docs: list[dict] = []
        self.indexes: list[tuple[list, dict]] = []

    def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))

    def _matches(self, doc, query):
        return all(doc.get(key) == value for key, value in query.items())

    def replace_one(self, query, doc, upsert=False):
        assert upsert, "adapter must upsert (idempotent writes)"
        for i, existing in enumerate(self.docs):
            if self._matches(existing, query):
                self.docs[i] = dict(doc)
                return
        self.docs.append(dict(doc))

    def find_one(self, query):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def delete_many(self, query):
        kept = [doc for doc in self.docs if not self._matches(doc, query)]
        removed = len(self.docs) - len(kept)
        self.docs = kept
        return removed


class _Database:
    def __init__(self, collections: dict[str, _Collection]):
        self._collections = collections

    def __getitem__(self, name):
        return self._collections[name]


class _Client:
    def __init__(self, collections):
        self.database = _Database(collections)

    def __getitem__(self, _name):
        return self.database


def _approval(group_id="cig:a", project="p1"):
    return CandidateIdentityGroupApproval(
        group_id=group_id, project_id=project, expected_revision=2,
        canonical_memory_id="mem:1",
        steps=(
            GroupApprovalStep(
                candidate_id="cand:a", status=GroupApprovalStepStatus.APPLIED,
                action="create", memory_id="mem:1", version=1, error=None,
            ),
            GroupApprovalStep(
                candidate_id="cand:b", status=GroupApprovalStepStatus.FAILED,
                action=None, memory_id=None, version=None,
                error="ProviderError",
            ),
            GroupApprovalStep(
                candidate_id="cand:c", status=GroupApprovalStepStatus.CONFLICT,
                action="conflict", memory_id="mem:1", version=1, error=None,
            ),
        ),
        created_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 9, 4, 10, 5, tzinfo=UTC),
    )


class MongoCandidateIdentityGroupApprovalRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.approvals = _Collection()
        # 비동기 잡(2026-12-04)의 컬렉션 — 잡 연산은 아래 실 Mongo 셀이 잰다
        # (fake 는 $nin·find_one_and_update 를 흉내 내지 않는다).
        self.jobs = _Collection()
        self.repo = MongoCandidateIdentityGroupApprovalRepository(
            _Client({"candidate_identity_group_approvals": self.approvals,
                     "candidate_identity_group_approval_jobs": self.jobs}),
            db_name="test",
        )

    def test_installs_index_on_project_axis(self):
        self.assertEqual(
            self.approvals.indexes,
            [(
                [("project_id", 1)],
                {"name": "candidate_identity_group_approvals_by_project"},
            )],
        )

    def test_round_trip_field_for_field(self):
        approval = _approval()
        self.repo.save(approval)

        self.assertEqual(self.repo.get("p1", "cig:a"), approval)
        self.assertIsNone(self.repo.get("p2", "cig:a"))
        self.assertIsNone(self.repo.get("p1", "cig:other"))

    def test_save_is_an_idempotent_upsert_per_group(self):
        self.repo.save(_approval())
        self.repo.save(_approval())

        self.assertEqual(len(self.approvals.docs), 1)

    def test_purge_project_removes_only_that_project(self):
        self.repo.save(_approval())
        self.repo.save(_approval("cig:b", project="p2"))

        self.repo.purge_project("p1")

        self.assertEqual(len(self.approvals.docs), 1)
        self.assertIsNone(self.repo.get("p1", "cig:a"))
        self.assertIsNotNone(self.repo.get("p2", "cig:b"))

    def test_installs_job_indexes_for_purge_and_claim(self):
        self.assertEqual(
            [kwargs["name"] for _keys, kwargs in self.jobs.indexes],
            ["candidate_identity_group_approval_jobs_by_project",
             "candidate_identity_group_approval_jobs_claim"],
        )


# --- 실 Mongo round-trip (test-mongo 있을 때만) ------------------------------

_MONGO_AVAILABLE = False
try:
    if _PYMONGO_AVAILABLE:
        _probe = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        _probe.admin.command("ping")
        _probe.close()
        _MONGO_AVAILABLE = True
except (ConnectionFailure, PyMongoError):  # pragma: no cover
    pass


@unittest.skipUnless(_MONGO_AVAILABLE, "test-mongo (rs-test) not reachable")
class MongoCandidateIdentityGroupApprovalLiveRoundTripTest(unittest.TestCase):
    """같은 service 계약을 실 Mongo에서 잰다 — naive datetime 읽기 경계(_aware)."""

    def setUp(self):
        self._client = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        self._db_name = f"identity_group_approvals_test_{uuid.uuid4().hex}"
        self.repo = MongoCandidateIdentityGroupApprovalRepository(
            self._client, db_name=self._db_name
        )
        self.service = CandidateIdentityGroupApprovalService(self.repo)

    def tearDown(self):
        self._client.drop_database(self._db_name)
        self._client.close()

    def test_round_trip_isolation_and_purge(self):
        stored = self.service.save(_approval())
        self.service.save(_approval("cig:b", project="p2"))

        self.assertEqual(self.service.get("p1", "cig:a"), stored)
        self.assertIsNone(self.service.get("p2", "cig:a"))

        self.service.purge_project("p1")

        self.assertIsNone(self.service.get("p1", "cig:a"))
        self.assertIsNotNone(self.service.get("p2", "cig:b"))

    def _enqueue(self, group_id="cig:a", project="p1", revision=2):
        return self.service.enqueue_job(
            project_id=project, group_id=group_id,
            expected_revision=revision, requested_by="user-1",
        )

    def test_job_round_trip_field_for_field(self):
        queued = self._enqueue()
        self.assertEqual(self.service.get_job("p1", "cig:a"), queued)
        self.assertIsNone(self.service.get_job("p2", "cig:a"))

        claimed = self.service.claim_next_job(claim_timeout_seconds=900)
        self.assertEqual(claimed.status, GroupApprovalJobStatus.RUNNING)
        result = GroupApprovalJobResult(
            expected_revision=2, canonical_memory_id="mem:1",
            steps=_approval().steps, changed=1,
        )
        done = self.service.finish_job(claimed, result=result)

        self.assertEqual(self.service.get_job("p1", "cig:a"), done)
        self.assertEqual(done.result, result)

    def test_an_active_job_absorbs_a_second_enqueue(self):
        # under-strict: 활성 잡을 덮으면 같은 그룹이 두 번 판정된다.
        first = self._enqueue()
        second = self._enqueue()
        self.assertEqual(second.request_id, first.request_id)

        self.service.claim_next_job(claim_timeout_seconds=900)
        self.assertEqual(self._enqueue().request_id, first.request_id)

    def test_a_finished_job_is_replaced_by_a_new_enqueue(self):
        # over-strict: 끝난 잡까지 막으면 실패 멤버를 다시 누를 수 없다.
        first = self._enqueue()
        claimed = self.service.claim_next_job(claim_timeout_seconds=900)
        self.service.finish_job(claimed, result=None, error="not_found")

        second = self._enqueue()
        self.assertNotEqual(second.request_id, first.request_id)
        self.assertEqual(second.status, GroupApprovalJobStatus.QUEUED)

    def test_claim_takes_only_queued_or_lease_expired_jobs(self):
        self._enqueue()
        self.assertIsNotNone(self.service.claim_next_job(claim_timeout_seconds=900))
        # lease 안의 running 은 다시 집히지 않는다.
        self.assertIsNone(self.service.claim_next_job(claim_timeout_seconds=900))
        # lease 0 이면 만료다 — 죽은 워커의 잡을 다시 집는다.
        self.assertIsNotNone(self.service.claim_next_job(claim_timeout_seconds=0))

    def test_a_stolen_lease_cannot_overwrite_the_new_owner(self):
        self._enqueue()
        old_owner = self.service.claim_next_job(claim_timeout_seconds=900)
        new_owner = self.service.claim_next_job(claim_timeout_seconds=-1)
        self.assertNotEqual(old_owner.claimed_at, new_owner.claimed_at)

        self.service.finish_job(old_owner, result=None, error="internal_error")

        self.assertEqual(
            self.service.get_job("p1", "cig:a").status,
            GroupApprovalJobStatus.RUNNING,
        )

    def test_purge_removes_jobs_of_only_that_project(self):
        self._enqueue()
        self._enqueue("cig:b", project="p2")

        self.service.purge_project("p1")

        self.assertIsNone(self.service.get_job("p1", "cig:a"))
        self.assertIsNotNone(self.service.get_job("p2", "cig:b"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
