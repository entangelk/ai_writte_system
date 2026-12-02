"""B-1 — deterministic fake round-trip for the scratch Mongo adapter.

Closes the blocking finding in `docs/verifications/2026-07-20/writing_scratch_recovery.md`:
`MongoWritingScratchRepository` had no coverage in the standard suite, so a
`_doc`↔`_entry` field drift (a renamed key, a dropped `intent`) would surface
only in durable mode (`CORE_SOT_MONGO_URI` set) — exactly where "잃지 않기" has
to hold. Mirrors `test_writing_loop_audit_mongo.py` / `test_gate_findings_mongo.py`:
a fake collection exercised without a live Mongo.

Unlike the append-only loop audit, this store is **mutable** — the delete paths
(`delete_for_draft` on accept/discard, `delete_ids` on cap trim) are part of the
contract and are pinned here, including the over-strict guard that an empty trim
must not issue a wildcard delete.
"""

import unittest
from datetime import UTC, datetime

from services.application.app.writing.scratch import ScratchCandidate
from services.application.app.writing.scratch_mongo import (
    MongoWritingScratchRepository,
)


class _Cursor(list):
    def sort(self, keys):
        docs = list(self)
        for key, direction in reversed(keys):
            docs.sort(key=lambda doc: doc[key], reverse=(direction == -1))
        return _Cursor(docs)


class _DeleteResult:
    def __init__(self, deleted_count):
        self.deleted_count = deleted_count


def _matches(doc, query):
    for key, value in query.items():
        if isinstance(value, dict) and "$in" in value:
            if doc.get(key) not in value["$in"]:
                return False
        elif doc.get(key) != value:
            return False
    return True


class _Collection:
    def __init__(self):
        self.docs = {}
        self.indexes = []
        self.delete_queries = []

    def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))

    def insert_one(self, doc):
        self.docs[doc["_id"]] = dict(doc)

    def find(self, query):
        return _Cursor(
            doc for doc in self.docs.values() if _matches(doc, query)
        )

    def delete_many(self, query):
        self.delete_queries.append(query)
        victims = [
            doc["_id"] for doc in self.docs.values() if _matches(doc, query)
        ]
        for doc_id in victims:
            del self.docs[doc_id]
        return _DeleteResult(len(victims))


class _Database:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, name):
        assert name == "writing_drafts_scratch"
        return self.collection


class _Client:
    def __init__(self, collection):
        self.database = _Database(collection)

    def __getitem__(self, _name):
        return self.database


def _entry(entry_id, *, project="p", draft="d", minute=0, text="초안",
           intent=None, next_unit=None, request_id="wr1", version_id=None):
    return ScratchCandidate(
        id=entry_id, project_id=project, draft_id=draft, request_id=request_id,
        task_type="continue_scene", output_type="draft_patch",
        instruction="이어서 써줘", candidate_text=text,
        created_at=datetime(2026, 7, 20, 0, minute, tzinfo=UTC),
        intent=intent, next_unit=next_unit, version_id=version_id,
    )


class MongoWritingScratchRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.collection = _Collection()
        self.repo = MongoWritingScratchRepository(
            _Client(self.collection), db_name="test"
        )

    def test_installs_draft_created_index_with_stable_name(self):
        self.assertEqual(self.collection.indexes, [(
            [("project_id", 1), ("draft_id", 1), ("created_at", -1)],
            {"name": "writing_drafts_scratch_by_draft_created"},
        )])

    def test_add_and_list_round_trip_newest_first(self):
        earlier = _entry("wds:a", minute=1, text="오래된")
        later = _entry("wds:z", minute=5, text="최신", version_id="v9")
        with_intent = _entry(
            "wds:i", minute=3, intent="start_next_unit",
            next_unit={"title": "다음 장면", "goal": None})
        other_draft = _entry("wds:d2", draft="d2", minute=9)
        other_project = _entry("wds:p2", project="p2", minute=9)
        for entry in (earlier, later, with_intent, other_draft, other_project):
            self.repo.add(entry)

        listed = self.repo.list_for_draft("p", "d")
        # Field-for-field round trip (catches _doc↔_entry drift), newest first.
        self.assertEqual(listed, (later, with_intent, earlier))
        # Keyed by BOTH project and draft — neither neighbour leaks in.
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d2")),
            ("wds:d2",),
        )
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p2", "d")),
            ("wds:p2",),
        )

    def test_revise_target_round_trips(self):
        # 현재 글 수정(2026-12-02): 원문·위치가 저장되지 않으면 패드에서 적용할 구간을
        # 잃는다 — 도메인 fake 는 필드를 늘 들고 있어 스위트가 조용하다.
        from dataclasses import replace
        entry = replace(
            _entry("wds:r"), task_type="revise_text", output_type="replacement",
            target_text="원래 문장.", target_start=42)
        self.repo.add(entry)
        self.assertEqual(self.repo.list_for_draft("p", "d"), (entry,))

    def test_delete_for_draft_removes_only_that_draft(self):
        self.repo.add(_entry("wds:a"))
        self.repo.add(_entry("wds:b", minute=2))
        self.repo.add(_entry("wds:keep", draft="d2"))

        self.assertEqual(self.repo.delete_for_draft("p", "d"), 2)

        self.assertEqual(self.repo.list_for_draft("p", "d"), ())
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d2")),
            ("wds:keep",),
        )

    def test_delete_for_request_removes_only_the_matching_item(self):
        # Async-pad D2=A: accept retires only the accepted item (request_id
        # match), leaving siblings from other generates on the same draft.
        self.repo.add(_entry("wds:accepted", request_id="wr1"))
        self.repo.add(_entry("wds:other", request_id="wr2", minute=2))
        self.repo.add(_entry("wds:d2", draft="d2", request_id="wr1", minute=3))

        self.assertEqual(self.repo.delete_for_request("p", "d", "wr1"), 1)

        # The sibling on the same draft survives...
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d")),
            ("wds:other",),
        )
        # ...and the same request_id on ANOTHER draft is untouched (keyed by all
        # three: project, draft, request).
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d2")),
            ("wds:d2",),
        )

    def test_delete_one_removes_only_the_named_entry(self):
        # Per-item discard (2026-08-26). The delete_queries pin is over-strict:
        # the filter must carry BOTH project_id and _id — a bare-{"_id"} delete
        # would let one project retire another project's entry.
        self.repo.add(_entry("wds:drop", minute=1))
        self.repo.add(_entry("wds:keep", minute=2))
        self.repo.add(_entry("wds:p2", project="p2", minute=3))

        self.assertTrue(self.repo.delete_one("p", "wds:drop"))

        self.assertEqual(self.collection.delete_queries,
                         [{"project_id": "p", "_id": "wds:drop"}])
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d")),
            ("wds:keep",),
        )
        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p2", "d")),
            ("wds:p2",),
        )

    def test_delete_one_unknown_or_cross_project_returns_false(self):
        # Over-strict: no match (unknown id, or another project's id) → False
        # and the document survives untouched.
        self.repo.add(_entry("wds:p2", project="p2"))

        self.assertFalse(self.repo.delete_one("p", "wds:missing"))
        self.assertFalse(self.repo.delete_one("p", "wds:p2"))

        self.assertEqual(len(self.repo.list_for_draft("p2", "d")), 1)

    def test_delete_ids_removes_named_entries_only(self):
        self.repo.add(_entry("wds:drop", minute=1))
        self.repo.add(_entry("wds:keep", minute=2))

        self.repo.delete_ids(("wds:drop",))

        self.assertEqual(
            tuple(e.id for e in self.repo.list_for_draft("p", "d")),
            ("wds:keep",),
        )

    def test_empty_delete_ids_is_a_no_op(self):
        # Over-strict: a trim with nothing to drop must not reach Mongo at all.
        # Without the guard the query would be {"_id": {"$in": []}} — harmless
        # today, but the assertion pins that no unfiltered delete is issued.
        self.repo.add(_entry("wds:a"))

        self.repo.delete_ids(())

        self.assertEqual(self.collection.delete_queries, [])
        self.assertEqual(len(self.repo.list_for_draft("p", "d")), 1)

    def test_legacy_doc_without_intent_reads_none(self):
        # Under-strict: a doc written before `intent` existed still loads. The
        # present-field direction stays pinned by the round-trip assertion above.
        self.repo.add(_entry("wds:legacy"))
        self.collection.docs["wds:legacy"].pop("intent")

        restored = self.repo.list_for_draft("p", "d")[0]

        self.assertIsNone(restored.intent)

    def test_legacy_doc_without_version_id_reads_none(self):
        # Under-strict: a doc written before `version_id` (async-pad D7) existed
        # still loads, reading the absent field as None.
        self.repo.add(_entry("wds:legacy"))
        self.collection.docs["wds:legacy"].pop("version_id")

        restored = self.repo.list_for_draft("p", "d")[0]

        self.assertIsNone(restored.version_id)


if __name__ == "__main__":
    unittest.main()
