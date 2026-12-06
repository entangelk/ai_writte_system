"""동명이인 태그 C1(브리프 ``plans/character-same-name-homonym-decisions.md``,
오너 2026-12-06 D1=A·D2=C1·D3=A).

``POST /projects/{pid}/analysis/candidates/{cid}/homonym-tag`` {homonym_tag}:

- 검토 대기 인물 후보에 태그를 붙인 **검토 대기 새 버전**을 만든다. 옛 후보는
  ``superseded``·de-index·대기열 resolve. 정본은 만들지 않는다.
- 새 버전은 이름 키(이름+태그)가 같은 후보와 **판정 없이** 묶인다. 옛 그룹에서는
  가시 멤버가 아니게 되고, 옛 그룹 revision 이 올라 낡은 승인 요청을 막는다.
- 빈 태그는 태그를 지운다. 바뀌는 것이 없으면 400, 인물 외 400, terminal 409,
  없는 후보 404. 재전송은 replay(활동 행 없음).
- 승인하면 정본의 scope 는 태그까지 포함한다.

양방향:
- under — 태그 뒤 다시 묶지 않으면 그룹 셀이, 옛 후보를 supersede 하지 않으면
  검토함 셀이, revision 을 올리지 않으면 409 셀이 실패한다.
- over — 태그가 정본을 만들면 기억 0 단정이, replay 가 행을 남기면 활동 셀이,
  빈 태그를 거절하면 지우기 셀이 실패한다.
"""

import unittest

from services.application.app.analysis.models import AnalysisCandidateType
from tests.test_identity_group_approve import (
    _activity,
    _approve,
    _build,
    _memories,
    _no_change,
    _open_group,
    _ScriptedJudge,
    _seed_candidate,
)
from services.application.app.indexing.models import IndexSyncEvent

EVENT = AnalysisCandidateType.EVENT_OBSERVATION


def _tag(w, candidate_id, tag):
    return w["client"].post(
        f"/projects/{w['project_id']}/analysis/candidates/{candidate_id}/homonym-tag",
        json={"homonym_tag": tag},
    )


def _inbox(w):
    response = w["client"].get(f"/projects/{w['project_id']}/analysis/review-inbox")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _groups_of(items):
    """group_id → 후보 id 집합(그룹 없는 항목은 빠진다)."""
    groups: dict[str, set[str]] = {}
    for item in items:
        if item["identity_group"] is not None:
            groups.setdefault(item["identity_group"]["group_id"], set()).add(
                item["candidate_id"])
    return groups


def _status(w, candidate_id):
    return w["analysis"].get_candidate(
        project_id=w["project_id"], candidate_id=candidate_id).status.value


class HomonymTagTest(unittest.TestCase):
    def _seed(self, w):
        pid = w["project_id"]
        a = _seed_candidate(w["analysis"], project_id=pid, logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=pid, logical_key="b")
        c = _seed_candidate(w["analysis"], project_id=pid, logical_key="c",
                            payload={"name": "Ariel", "observation": "형사로 일한다"})
        d = _seed_candidate(w["analysis"], project_id=pid, logical_key="d",
                            payload={"name": "ariel", "observation": "수사를 맡았다",
                                     "homonym_tag": "형사"})
        group = _open_group(w["groups"], pid, a, b, c)
        return a, b, c, d, group

    def test_tag_moves_the_candidate_to_its_namesake(self):
        w = _build()
        a, b, c, d, group = self._seed(w)

        response = _tag(w, c.id, " 형사 ")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["original_candidate_id"], c.id)
        self.assertFalse(body["idempotent_replay"])
        tagged = body["candidate_id"]
        self.assertNotEqual(tagged, c.id)
        self.assertEqual(_status(w, c.id), "superseded")
        self.assertEqual(_status(w, tagged), "needs_review")
        items = _inbox(w)
        by_id = {item["candidate_id"]: item for item in items}
        self.assertEqual(by_id[tagged]["payload"], {
            "name": "Ariel", "observation": "형사로 일한다", "homonym_tag": "형사"})
        self.assertNotIn(c.id, by_id)
        groups = _groups_of(items)
        self.assertEqual(groups[group.group_id], {a.id, b.id})
        self.assertEqual(groups[body["group_id"]], {tagged, d.id})
        self.assertEqual(
            w["groups"].get_group(w["project_id"], group.group_id).revision, 1)
        self.assertEqual(len(_memories(w)), 0)
        events = {(entry.event, entry.source.mongo_id)
                  for entry in w["index_repo"].outbox_entries.values()}
        self.assertIn((IndexSyncEvent.CANDIDATE_REMOVED, c.id), events)
        self.assertIn((IndexSyncEvent.CANDIDATE_UPSERTED, tagged), events)
        relations = [r for r in w["groups"].list_relations(w["project_id"])
                     if tagged in (r.left_candidate_id, r.right_candidate_id)]
        self.assertEqual([r.source for r in relations], ["same_name"])

    def test_replay_returns_the_same_version_without_a_second_row(self):
        w = _build()
        _, _, c, _, _ = self._seed(w)
        first = _tag(w, c.id, "형사").json()

        again = _tag(w, c.id, "형사")

        self.assertEqual(again.status_code, 200, again.text)
        self.assertTrue(again.json()["idempotent_replay"])
        self.assertEqual(again.json()["candidate_id"], first["candidate_id"])
        rows = [row for row in _activity(w["client"], w["project_id"])
                if row["action"] == "candidate_homonym_tagged"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target_id"], c.id)

    def test_blank_tag_removes_it_and_rejoins_the_plain_name(self):
        w = _build()
        a, b, c, _, group = self._seed(w)
        tagged = _tag(w, c.id, "형사").json()["candidate_id"]

        response = _tag(w, tagged, "  ")

        self.assertEqual(response.status_code, 200, response.text)
        untagged = response.json()["candidate_id"]
        self.assertEqual(response.json()["group_id"], group.group_id)
        payload = w["analysis"].get_candidate(
            project_id=w["project_id"], candidate_id=untagged).payload
        self.assertNotIn("homonym_tag", payload)
        self.assertEqual(_groups_of(_inbox(w))[group.group_id], {a.id, b.id, untagged})

    def test_stale_group_approval_is_refused_after_a_tag(self):
        w = _build(_ScriptedJudge(_no_change()))
        _, _, c, _, group = self._seed(w)
        _tag(w, c.id, "형사")

        stale = _approve(w["client"], w["project_id"], group.group_id, revision=0)

        self.assertEqual(stale.status_code, 409, stale.text)

    def test_approving_the_tagged_group_keys_the_memory_by_name_and_tag(self):
        w = _build(_ScriptedJudge(_no_change()))
        _, _, c, _, _ = self._seed(w)
        new_group = _tag(w, c.id, "형사").json()["group_id"]

        approved = _approve(w["client"], w["project_id"], new_group, revision=0)

        self.assertEqual(approved.status_code, 200, approved.text)
        (memory,) = _memories(w)
        self.assertEqual(memory.scope.scope_id, "ariel#형사")

    def test_refusals(self):
        w = _build()
        pid = w["project_id"]
        a, _, _, _, _ = self._seed(w)
        event = _seed_candidate(w["analysis"], project_id=pid, logical_key="e",
                                candidate_type=EVENT, payload={"event": "폭풍"})
        cases = (
            ("인물 외", event.id, "형사", 400),
            ("바뀌는 것 없음", a.id, "", 400),
            ("없는 후보", "missing", "형사", 404),
        )
        for label, candidate_id, tag, status in cases:
            with self.subTest(label):
                self.assertEqual(_tag(w, candidate_id, tag).status_code, status)
        w["client"].post(f"/projects/{pid}/analysis/candidates/{a.id}/reject")
        self.assertEqual(_tag(w, a.id, "형사").status_code, 409)
        self.assertEqual(
            [row for row in _activity(w["client"], pid)
             if row["action"] == "candidate_homonym_tagged"], [])


if __name__ == "__main__":
    unittest.main()


class NameCorrectionJoinsTheSameNameTest(unittest.TestCase):
    """그룹 이름 교정 뒤 같은 이름의 그룹과 합친다(2026-12-06 v1.9.12 코퍼스 보강).

    관측: 추출기가 앞 회차에서 이름 대신 호칭을 써, 같은 인물이 '호칭' 그룹과
    '이름' 그룹으로 갈렸다. 작가가 호칭 그룹 이름을 고치면 같은 이름 = 같은 인물
    규칙대로 하나가 돼야 한다.

    under — 합치지 않으면 두 방향 셀이 모두, over — 다른 이름까지 합치면 무관 셀이
    실패한다."""

    def _two_groups(self, w, *, label_first):
        pid = w["project_id"]
        label = {"name": "주인공", "observation": "호칭으로 적힌 관찰"}
        real = {"name": "Mina", "observation": "이름으로 적힌 관찰"}
        first, second = (label, real) if label_first else (real, label)
        a = _seed_candidate(w["analysis"], project_id=pid, logical_key="a", payload=first)
        b = _seed_candidate(w["analysis"], project_id=pid, logical_key="b", payload=first)
        older = _open_group(w["groups"], pid, a, b)
        w["clock"].advance()
        c = _seed_candidate(w["analysis"], project_id=pid, logical_key="c", payload=second)
        d = _seed_candidate(w["analysis"], project_id=pid, logical_key="d", payload=second)
        newer = _open_group(w["groups"], pid, c, d)
        return (older, newer) if label_first else (newer, older)

    def _correct(self, w, group):
        return w["client"].post(
            f"/projects/{w['project_id']}/analysis/review-inbox/groups/{group.group_id}/correct-name",
            json={"expected_revision": 0, "name": "Mina"})

    def test_a_newer_label_group_moves_into_the_older_name_group(self):
        w = _build()
        label_group, name_group = self._two_groups(w, label_first=False)

        response = self._correct(w, label_group)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["merged_group_id"], name_group.group_id)
        groups = _groups_of(_inbox(w))
        self.assertEqual(list(groups), [name_group.group_id])
        self.assertEqual(len(groups[name_group.group_id]), 4)

    def test_an_older_label_group_absorbs_the_name_group(self):
        w = _build()
        label_group, name_group = self._two_groups(w, label_first=True)

        response = self._correct(w, label_group)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["merged_group_id"])
        groups = _groups_of(_inbox(w))
        self.assertEqual(list(groups), [label_group.group_id])
        self.assertEqual(len(groups[label_group.group_id]), 4)
        self.assertEqual(
            w["groups"].get_group(w["project_id"], name_group.group_id).status.value,
            "closed")

    def test_a_different_name_is_left_alone(self):
        w = _build()
        label_group, name_group = self._two_groups(w, label_first=False)

        response = w["client"].post(
            f"/projects/{w['project_id']}/analysis/review-inbox/groups/{label_group.group_id}/correct-name",
            json={"expected_revision": 0, "name": "Sora"})

        self.assertIsNone(response.json()["merged_group_id"])
        self.assertEqual(len(_groups_of(_inbox(w))), 2)
