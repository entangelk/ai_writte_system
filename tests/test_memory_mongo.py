"""Live MongoDB integration tests for the Phase 2B.1 memory adapter."""

import os
import unittest
import uuid

try:
    from pymongo import MongoClient
    from pymongo.errors import ConnectionFailure, PyMongoError

    from services.application.app.memory.mongo_repository import MongoMemoryRepository

    _PYMONGO_AVAILABLE = True
except ImportError:
    MongoClient = None
    ConnectionFailure = PyMongoError = Exception
    MongoMemoryRepository = None
    _PYMONGO_AVAILABLE = False

from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.memory.models import MemoryStatus, PromotionMode
from services.application.app.memory.service import MemoryService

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


_MONGO_AVAILABLE = _probe_mongo()


def _candidate(*, candidate_id="candidate-1", confidence=0.8):
    return AnalysisCandidate(
        id=candidate_id,
        project_id="project-1",
        job_id="analysis-job-1",
        task_id="analysis-task-1",
        candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
        action=AnalysisCandidateAction.CREATE,
        status=AnalysisCandidateStatus.NEEDS_REVIEW,
        provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=confidence,
        source_ref_ids=("source-ref-1",),
        payload={"name": "민아", "observation": "민아가 편지를 발견했다."},
    )


@unittest.skipUnless(_MONGO_AVAILABLE, "requires a reachable MongoDB")
class MongoMemoryRepositoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._client = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        self._db_name = f"memory_test_{uuid.uuid4().hex}"
        self.repo = MongoMemoryRepository(self._client, db_name=self._db_name)

    def tearDown(self) -> None:
        self._client.drop_database(self._db_name)
        self._client.close()

    def test_resolution_plans_overwrite_clear_and_purge_by_project(self):
        self.repo.put_resolution_plan("project-1", "question-1", 12)
        self.repo.put_resolution_plan("project-2", "question-2", 14)
        self.repo.put_resolution_plan("project-1", "question-1", 3)
        fresh = MongoMemoryRepository(self._client, db_name=self._db_name)
        self.assertEqual(fresh.list_resolution_plans("project-1"), {"question-1": 3})
        fresh.put_resolution_plan("project-1", "question-1", None)
        self.assertEqual(fresh.list_resolution_plans("project-1"), {})
        fresh.put_resolution_plan("project-1", "question-1", 9)
        fresh.purge_project("project-1")
        self.assertEqual(fresh.list_resolution_plans("project-1"), {})
        self.assertEqual(fresh.list_resolution_plans("project-2"), {"question-2": 14})

    def test_promoted_memory_round_trips_through_fresh_service(self):
        service = MemoryService(self.repo, auto_promotion_threshold=0.5)
        candidate = _candidate(confidence=0.8)

        result = service.auto_promote_candidate(
            project_id="project-1", candidate=candidate
        )
        self.assertIsNotNone(result)

        reread = MemoryService(self.repo)
        fetched = reread.get_memory(
            project_id="project-1", memory_id=result.memory.id
        )
        self.assertEqual(fetched.status, MemoryStatus.CANONICAL)
        self.assertEqual(fetched.version, 1)
        self.assertEqual(fetched.promotion_mode, PromotionMode.AUTO_THRESHOLD)
        self.assertEqual(fetched.applied_threshold, 0.5)
        self.assertEqual(fetched.source_candidate_id, candidate.id)
        self.assertEqual(dict(fetched.payload), dict(candidate.payload))
        self.assertEqual(
            reread.list_memories(project_id="project-1"), (result.memory,)
        )

    def test_repeated_promotion_replays_via_find_without_second_write(self):
        # A fresh service shares no in-process state; idempotency is served by
        # the Mongo find_memory_by_candidate lookup, not a second insert.
        candidate = _candidate()
        first = MemoryService(self.repo).promote_candidate(
            project_id="project-1", candidate=candidate, mode=PromotionMode.MANUAL
        )
        replay = MemoryService(self.repo).promote_candidate(
            project_id="project-1", candidate=candidate, mode=PromotionMode.MANUAL
        )

        self.assertFalse(first.idempotent_replay)
        self.assertTrue(replay.idempotent_replay)
        self.assertEqual(replay.memory.id, first.memory.id)
        self.assertEqual(
            len(MemoryService(self.repo).list_memories(project_id="project-1")), 1
        )

    def test_versioned_update_round_trips_supersedes_and_status(self):
        # Phase 2B.4: a versioned update inserts a new canonical version and
        # supersedes the prior entry. A fresh service must read back the new
        # version's supersedes link and the prior entry's superseded status.
        prior_cand = _candidate(candidate_id="candidate-prior", confidence=0.5)
        prior = MemoryService(self.repo).promote_candidate(
            project_id="project-1", candidate=prior_cand, mode=PromotionMode.MANUAL
        ).memory

        update_cand = AnalysisCandidate(
            id="candidate-update",
            project_id="project-1",
            job_id="analysis-job-2",
            task_id="analysis-task-2",
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            action=AnalysisCandidateAction.CREATE,
            status=AnalysisCandidateStatus.NEEDS_REVIEW,
            provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=0.9,
            source_ref_ids=("source-ref-2",),
            payload={"name": "민아", "observation": "민아가 진실을 알았다."},
        )
        result = MemoryService(self.repo).record_updated_version(
            project_id="project-1",
            candidate=update_cand,
            target_memory_id=prior.id,
        )

        reread = MemoryService(self.repo)
        new_entry = reread.get_memory(
            project_id="project-1", memory_id=result.memory.id
        )
        self.assertEqual(new_entry.version, 2)
        self.assertEqual(new_entry.status, MemoryStatus.CANONICAL)
        self.assertEqual(new_entry.supersedes, prior.id)
        self.assertEqual(
            new_entry.source_ref_ids, ("source-ref-1", "source-ref-2")
        )
        old_entry = reread.get_memory(project_id="project-1", memory_id=prior.id)
        self.assertEqual(old_entry.status, MemoryStatus.SUPERSEDED)
        self.assertIsNone(old_entry.supersedes)

    def test_manual_edit_round_trips_and_replays_through_fresh_services(self):
        # 정본 기억 수동 수정(2026-10-06): 사람 편집도 후보 경로와 같은 append-only
        # 사슬을 이룬다. fresh service 둘로 재시도 재생(replay)까지 잰다 — 멱등이
        # Mongo 의 후보 유일 인덱스(manual:{key} 리터럴)에서 나오는 것이므로
        # in-process 상태가 없어도 성립해야 한다.
        candidate = _candidate(candidate_id="candidate-origin", confidence=0.5)
        promoted = MemoryService(self.repo).promote_candidate(
            project_id="project-1", candidate=candidate, mode=PromotionMode.MANUAL
        ).memory

        first = MemoryService(self.repo).edit_canonical_version(
            project_id="project-1",
            target_memory_id=promoted.id,
            base_version=1,
            idempotency_key="edit-1",
            payload={"name": "민아", "observation": "민아가 편지를 숨겼다."},
        )
        replay = MemoryService(self.repo).edit_canonical_version(
            project_id="project-1",
            target_memory_id=promoted.id,
            base_version=1,
            idempotency_key="edit-1",
            payload={"name": "민아", "observation": "민아가 편지를 숨겼다."},
        )

        reread = MemoryService(self.repo)
        self.assertFalse(first.idempotent_replay)
        self.assertTrue(replay.idempotent_replay)
        self.assertEqual(replay.memory.id, first.memory.id)
        edited = reread.get_memory(
            project_id="project-1", memory_id=first.memory.id
        )
        self.assertEqual(edited.version, 2)
        self.assertEqual(edited.status, MemoryStatus.CANONICAL)
        self.assertEqual(edited.supersedes, promoted.id)
        self.assertEqual(edited.provenance, AnalysisProvenance.HUMAN_EDITED)
        self.assertEqual(edited.source_candidate_id, "manual:edit-1")
        self.assertEqual(
            edited.payload["observation"], "민아가 편지를 숨겼다."
        )
        old = reread.get_memory(project_id="project-1", memory_id=promoted.id)
        self.assertEqual(old.status, MemoryStatus.SUPERSEDED)
        self.assertEqual(
            len(reread.list_memories(project_id="project-1")), 2
        )

    def test_merge_round_trips_the_forward_link_through_fresh_services(self):
        # 정본 병합(2026-10-06, A안): merged_into 앞링크가 Mongo 왕복에서 살아야
        # 한다. 병합 이전의 옛 행에는 그 필드가 없다 — 결측은 None 이어야 한다.
        first = MemoryService(self.repo).promote_candidate(
            project_id="project-1",
            candidate=_candidate(candidate_id="candidate-a"),
            mode=PromotionMode.MANUAL,
        ).memory
        second = MemoryService(self.repo).promote_candidate(
            project_id="project-1",
            candidate=AnalysisCandidate(
                id="candidate-b",
                project_id="project-1",
                job_id="analysis-job-2",
                task_id="analysis-task-2",
                candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
                action=AnalysisCandidateAction.CREATE,
                status=AnalysisCandidateStatus.NEEDS_REVIEW,
                provenance=AnalysisProvenance.SOURCE_OBSERVED,
                confidence=0.5,
                source_ref_ids=("source-ref-b",),
                payload={"name": "주인공", "observation": "폭풍을 마주 선다"},
            ),
            mode=PromotionMode.MANUAL,
        ).memory

        merged = MemoryService(self.repo).merge_canonical_entries(
            project_id="project-1",
            survivor_memory_id=second.id,
            absorbed_memory_id=first.id,
            base_survivor_version=1,
            base_absorbed_version=1,
            idempotency_key="merge-1",
            payload={"name": "주인공", "observation": "편지를 발견하고 폭풍을 마주 선다"},
        ).memory

        reread = MemoryService(self.repo)
        self.assertEqual(merged.version, 2)
        self.assertEqual(merged.supersedes, second.id)
        reread_absorbed = reread.get_memory(
            project_id="project-1", memory_id=first.id
        )
        self.assertEqual(reread_absorbed.status, MemoryStatus.SUPERSEDED)
        self.assertEqual(reread_absorbed.merged_into, merged.id)
        # 병합 이전 항목과 병합 결과 자체의 앞링크는 None — 옛 행 결측과 같은 값.
        self.assertIsNone(
            reread.get_memory(project_id="project-1", memory_id=second.id)
            .merged_into
        )
        self.assertIsNone(merged.merged_into)
        # 근거 유니온은 순서 보존 — 생존 쪽 근거가 먼저 온다(API 셀과 같은 계약).
        self.assertEqual(
            list(reread.get_memory(
                project_id="project-1", memory_id=merged.id
            ).source_ref_ids),
            ["source-ref-b", "source-ref-1"],
        )

    def test_unique_index_rejects_second_promotion_of_same_candidate(self):
        # Directly exercise the race guard: a second insert for the same
        # (project_id, source_candidate_id) must surface DuplicatePromotionRequest
        # regardless of a differing memory id.
        from services.application.app.memory.models import MemoryEntry
        from services.application.app.memory.repository import (
            DuplicatePromotionRequest,
        )

        base = MemoryEntry(
            id="memory-a",
            project_id="project-1",
            memory_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            status=MemoryStatus.CANONICAL,
            provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=0.8,
            source_ref_ids=("source-ref-1",),
            payload={"name": "민아", "observation": "x"},
            version=1,
            analysis_job_id="analysis-job-1",
            source_candidate_id="candidate-1",
            promotion_mode=PromotionMode.MANUAL,
            applied_threshold=None,
        )
        self.repo.put_memory(base)
        from dataclasses import replace

        with self.assertRaises(DuplicatePromotionRequest):
            self.repo.put_memory(replace(base, id="memory-b"))

    def test_purge_removes_all_project_memory_leaving_others(self):
        # D8-6b: project 의 memory 전부 파기(직접 project_id 스코프). 인접 project 유지.
        from services.application.app.memory.models import (
            MemoryEntry,
            MemoryStatus,
            PromotionMode,
        )
        from services.application.app.analysis.models import (
            AnalysisCandidateType,
            AnalysisProvenance,
        )

        def _entry(memory_id, project_id, candidate_id):
            return MemoryEntry(
                id=memory_id,
                project_id=project_id,
                memory_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
                status=MemoryStatus.CANONICAL,
                provenance=AnalysisProvenance.SOURCE_OBSERVED,
                confidence=0.8,
                source_ref_ids=("source-ref-1",),
                payload={"name": "x", "observation": "y"},
                version=1,
                analysis_job_id="analysis-job-1",
                source_candidate_id=candidate_id,
                promotion_mode=PromotionMode.MANUAL,
                applied_threshold=None,
            )

        self.repo.put_memory(_entry("memory-1", "project-1", "candidate-1"))
        self.repo.put_memory(_entry("memory-2", "project-2", "candidate-2"))

        self.repo.purge_project("project-1")

        self.assertEqual(self.repo.list_memories_for_project("project-1"), ())
        self.assertEqual(len(self.repo.list_memories_for_project("project-2")), 1)


if __name__ == "__main__":
    unittest.main()
