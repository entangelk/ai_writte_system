"""검토함 페이지 나누기(SoT v1.9.9, 브리프 A — 오너 2026-12-06).

계약:
- 목록은 **항목** 단위로 자른다. 항목 = 그룹 하나 또는 그룹 없는 후보 하나.
  그룹 구성원은 페이지 경계에서 쪼개지지 않는다.
- 순서는 화면이 써 온 "첫 등장"(후보 id 순, 그룹은 첫 구성원 자리)이다.
- 커서는 마지막 항목의 키(첫 후보 id)다. 앞 항목이 검토로 빠져도 뒤 항목을
  건너뛰지 않는다.
- 기본 50 · 상한 200. 개수는 ``…/review-inbox/summary``.

양방향:
- under-strict: 후보 단위로 자르거나(그룹 쪼개짐), 오프셋으로 자르거나(검토 뒤
  건너뜀), 상한이 없거나, 페이지가 겹치거나 빠지면 실패.
- over-strict: 커서를 따라 끝까지 가면 검토함 전부가 정확히 한 번씩 나와야
  한다 — 과하게 거르면 실패. ``summary`` 가 후보 id 경로에 먹히면 실패.
"""

import unittest

from tests.test_review_inbox_identity_groups import (
    _build,
    _open_group,
    _seed_candidate,
)


def _seed(analysis, groups, project_id, *, grouped: int, lone: int):
    """그룹(구성원 2) ``grouped`` 개와 혼자인 후보 ``lone`` 개를 섞어 만든다."""
    group_members = []
    for index in range(grouped):
        pair = [
            _seed_candidate(analysis, project_id=project_id,
                            logical_key=f"g{index}{side}",
                            payload={"name": f"G{index}", "observation": side})
            for side in ("a", "b")
        ]
        group_members.append(pair)
    lone_ids = [
        _seed_candidate(analysis, project_id=project_id, logical_key=f"l{index}",
                        payload={"name": f"L{index}", "observation": "x"}).id
        for index in range(lone)
    ]
    for pair in group_members:
        _open_group(groups, project_id, *pair)
    return [[c.id for c in pair] for pair in group_members], lone_ids


def _page(client, project_id, **params):
    response = client.get(
        f"/projects/{project_id}/analysis/review-inbox", params=params
    )
    assert response.status_code == 200, response.text
    return response.json()


def _walk(client, project_id, limit):
    pages, cursor = [], None
    while True:
        params = {"limit": limit}
        if cursor is not None:
            params["after"] = cursor
        body = _page(client, project_id, **params)
        pages.append(body)
        cursor = body["next_cursor"]
        if cursor is None:
            return pages
        assert len(pages) < 50, "cursor never ends"


def _entries_of(items):
    """화면의 buildEntries 와 같은 규칙으로 항목을 센다."""
    keys, seen_groups = [], set()
    for item in items:
        group = item["identity_group"]
        if group is None:
            keys.append(item["candidate_id"])
        elif group["group_id"] not in seen_groups:
            seen_groups.add(group["group_id"])
            keys.append(group["group_id"])
    return keys


class EntryPagingTest(unittest.TestCase):
    def test_pages_cut_at_entries_and_cover_the_inbox_once(self):
        client, analysis, groups, _clock, project_id = _build()
        pairs, lone = _seed(analysis, groups, project_id, grouped=3, lone=4)

        pages = _walk(client, project_id, limit=3)

        self.assertEqual([len(_entries_of(p["items"])) for p in pages], [3, 3, 1])
        self.assertTrue(all(p["total_entries"] == 7 for p in pages))
        seen = [item["candidate_id"] for p in pages for item in p["items"]]
        self.assertEqual(len(seen), len(set(seen)), "pages overlap")
        self.assertEqual(
            sorted(seen), sorted([cid for pair in pairs for cid in pair] + lone)
        )
        # 그룹 구성원은 같은 페이지에 있다.
        for pair in pairs:
            homes = {
                index for index, p in enumerate(pages)
                for item in p["items"] if item["candidate_id"] in pair
            }
            self.assertEqual(len(homes), 1, f"group split across pages: {homes}")

    def test_unpaged_order_matches_the_concatenated_pages(self):
        client, analysis, groups, _clock, project_id = _build()
        _seed(analysis, groups, project_id, grouped=2, lone=3)

        whole = _page(client, project_id, limit=200)["items"]
        paged = [i for p in _walk(client, project_id, limit=2) for i in p["items"]]

        self.assertEqual(
            [i["candidate_id"] for i in paged], [i["candidate_id"] for i in whole]
        )

    def test_default_page_is_fifty_and_limit_is_capped(self):
        client, analysis, groups, _clock, project_id = _build()
        _seed(analysis, groups, project_id, grouped=0, lone=52)

        body = _page(client, project_id)
        self.assertEqual(len(body["items"]), 50)
        self.assertIsNotNone(body["next_cursor"])
        self.assertEqual(body["total_entries"], 52)
        rest = _page(client, project_id, after=body["next_cursor"])
        self.assertEqual(len(rest["items"]), 2)
        self.assertIsNone(rest["next_cursor"])
        for bad in (0, 201):
            response = client.get(
                f"/projects/{project_id}/analysis/review-inbox",
                params={"limit": bad},
            )
            self.assertEqual(response.status_code, 422, bad)

    def test_reviewing_an_earlier_item_does_not_skip_later_ones(self):
        client, analysis, groups, _clock, project_id = _build()
        _pairs, lone = _seed(analysis, groups, project_id, grouped=0, lone=5)

        first = _page(client, project_id, limit=2)
        reviewed = first["items"][0]["candidate_id"]
        rejected = client.post(
            f"/projects/{project_id}/analysis/candidates/{reviewed}/reject"
        )
        self.assertEqual(rejected.status_code, 200, rejected.text)
        rest = _page(client, project_id, limit=10, after=first["next_cursor"])

        seen = [i["candidate_id"] for i in first["items"] + rest["items"]]
        self.assertEqual(sorted(seen), sorted(lone))
        self.assertEqual(rest["total_entries"], 4)


class SummaryTest(unittest.TestCase):
    def test_summary_counts_the_inbox_without_listing_it(self):
        client, analysis, groups, _clock, project_id = _build()
        _seed(analysis, groups, project_id, grouped=2, lone=3)

        response = client.get(
            f"/projects/{project_id}/analysis/review-inbox/summary"
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {"project_id": project_id, "candidate_count": 7,
             "gate_finding_count": 0},
        )

    def test_summary_of_a_missing_project_is_404(self):
        client, _analysis, _groups, _clock, _project_id = _build()
        response = client.get("/projects/missing/analysis/review-inbox/summary")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
