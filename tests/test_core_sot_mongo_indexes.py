"""Unit tests for Core SOT MongoDB index setup.

These tests do not require a running MongoDB. They pin the adapter's required
index calls and the stable setup error raised when MongoDB rejects a conflicting
pre-existing index.
"""

import unittest

try:
    from pymongo.errors import OperationFailure

    from services.application.app.core_sot.mongo_repository import (
        MongoCoreSotRepository,
        MongoRepositorySetupError,
    )

    _PYMONGO_AVAILABLE = True
except ImportError:
    OperationFailure = Exception
    MongoCoreSotRepository = None
    MongoRepositorySetupError = RuntimeError
    _PYMONGO_AVAILABLE = False


class _FakeCollection:
    def __init__(self, *, fail_on_name: str | None = None) -> None:
        self.fail_on_name = fail_on_name
        self.calls = []

    def create_index(self, keys, **kwargs):
        self.calls.append((list(keys), dict(kwargs)))
        if kwargs.get("name") == self.fail_on_name:
            raise OperationFailure("conflicting index spec")
        return kwargs.get("name")


def _repo_with_indexes(*, fail_on_name: str | None = None):
    repo = object.__new__(MongoCoreSotRepository)
    repo._versions = _FakeCollection(fail_on_name=fail_on_name)
    repo._project_briefs = _FakeCollection(fail_on_name=fail_on_name)
    repo._blocks = _FakeCollection(fail_on_name=fail_on_name)
    repo._source_refs = _FakeCollection(fail_on_name=fail_on_name)
    repo._drafts = _FakeCollection(fail_on_name=fail_on_name)
    repo._writing_accept_receipts = _FakeCollection(fail_on_name=fail_on_name)
    repo._chapters = _FakeCollection(fail_on_name=fail_on_name)
    repo._scene_notes = _FakeCollection(fail_on_name=fail_on_name)
    repo._scene_drafts = _FakeCollection(fail_on_name=fail_on_name)
    repo._projects = _FakeCollection(fail_on_name=fail_on_name)
    return repo


@unittest.skipUnless(_PYMONGO_AVAILABLE, "pymongo is not installed")
class MongoIndexSetupTests(unittest.TestCase):
    def test_ordered_unit_index_is_installed_only_by_explicit_migration(self):
        """OU migration installs the unique project/position boundary explicitly."""
        repo = _repo_with_indexes()

        repo.ensure_indexes()
        # v1.9.8: ensure_indexes 는 drafts 에 질의 인덱스만 건다 — unique 는 없다.
        self.assertEqual(
            [kwargs.get("unique") for _keys, kwargs in repo._drafts.calls],
            [None],
        )
        repo._drafts.calls.clear()

        repo.ensure_draft_position_index()
        self.assertEqual(
            repo._drafts.calls,
            [
                (
                    [("project_id", 1), ("position", 1)],
                    {"unique": True, "name": "uniq_draft_position"},
                )
            ],
        )

    def test_ensure_indexes_creates_required_absent_indexes(self):
        """Under-strict guard: every required query index must be requested."""

        repo = _repo_with_indexes()

        repo.ensure_indexes()

        self.assertEqual(
            repo._versions.calls,
            [
                (
                    [
                        ("project_id", 1),
                        ("draft_id", 1),
                        ("idempotency_key", 1),
                    ],
                    {"unique": True, "name": "uniq_save_request"},
                ),
                (
                    [("draft_id", 1), ("version_number", 1)],
                    {"name": "versions_by_draft"},
                ),
            ],
        )
        # v1.9.8: 목록 질의 인덱스 — 정렬 키(_id)를 꼬리에 둔다.
        self.assertEqual(
            repo._projects.calls,
            [([("owner_id", 1), ("_id", 1)], {"name": "projects_by_owner"})],
        )
        self.assertEqual(
            repo._drafts.calls,
            [([("project_id", 1), ("_id", 1)], {"name": "drafts_by_project"})],
        )
        self.assertEqual(
            repo._blocks.calls,
            [
                (
                    [("snapshot_id", 1), ("block_index", 1)],
                    {"name": "blocks_by_snapshot"},
                )
            ],
        )
        self.assertEqual(
            repo._project_briefs.calls,
            [
                (
                    [("project_id", 1), ("version_number", 1)],
                    {"unique": True, "name": "uniq_project_brief_version"},
                ),
                (
                    [("project_id", 1), ("idempotency_key", 1)],
                    {"unique": True, "name": "uniq_project_brief_request"},
                ),
            ],
        )
        self.assertEqual(
            repo._source_refs.calls,
            [
                (
                    [
                        ("project_id", 1),
                        ("snapshot_id", 1),
                        ("start_offset", 1),
                        ("end_offset", 1),
                        ("_id", 1),
                    ],
                    {"name": "source_refs_by_project_snapshot"},
                )
            ],
        )
        # W3: the accept receipt idempotency boundary (§3.3) must be requested.
        self.assertEqual(
            repo._writing_accept_receipts.calls,
            [
                (
                    [("project_id", 1), ("idempotency_key", 1)],
                    {"unique": True, "name": "uniq_writing_accept_receipt"},
                )
            ],
        )
        # v1.8.9: the Chapter per-project position boundary must be requested.
        self.assertEqual(
            repo._chapters.calls,
            [
                (
                    [("project_id", 1), ("position", 1)],
                    {"unique": True, "name": "uniq_chapter_position"},
                )
            ],
        )
        # 장면 메모 Slice 0: Scene 당 현재 메모 한 건이라는 계약의 저장소 경계.
        self.assertEqual(
            repo._scene_notes.calls,
            [
                (
                    [("project_id", 1), ("draft_id", 1)],
                    {"unique": True, "name": "uniq_scene_note"},
                )
            ],
        )
        # 다음 장면 자동 생성(2026-12-02): Scene 당 초안 한 건 · 요청 하나당 장면 하나.
        self.assertEqual(
            repo._scene_drafts.calls,
            [
                (
                    [("project_id", 1), ("draft_id", 1)],
                    {"unique": True, "name": "uniq_scene_draft"},
                ),
                (
                    [("project_id", 1), ("source_request_id", 1)],
                    {"unique": True, "name": "uniq_scene_draft_request"},
                ),
            ],
        )

    def test_conflicting_index_failure_is_stable_setup_error(self):
        """Over-strict guard: a conflicting index must not look like save logic."""

        repo = _repo_with_indexes(fail_on_name="uniq_save_request")

        with self.assertRaises(MongoRepositorySetupError) as raised:
            repo.ensure_indexes()

        self.assertIsInstance(raised.exception.__cause__, OperationFailure)


if __name__ == "__main__":
    unittest.main()
