"""목록 API 의 저장소 왕복이 원고 수에 비례하지 않는다(v1.9.8).

600화 코퍼스 복제본에서 원고 목록 하나가 Mongo 를 ~4,200번 왕복했다(원고마다
프로젝트·장 목록·원고·버전·job 조회). 왕복 한 번이 ~0.6ms 라 화수에 비례해
초 단위가 됐다. 저장소 호출 횟수는 Mongo 왕복 횟수와 같으므로 in-memory 저장소의
호출을 세어 잠근다.

- under-strict: 원고별 조회가 다시 생기면 원고 2개와 6개의 호출 수가 달라져 실패.
- over-strict: 일괄 조회로 바꾸며 최신 버전·분석 상태를 잘못 짝지으면(버전 없는
  원고, 버전이 둘인 원고, job 없는 버전) 내용 셀이 실패.

검토함도 같다(600화 복제본에서 목록·단건 모두 ~3초): 후보마다 승격 여부, 그룹마다
그룹·멤버 조회를 하던 것을 일괄로 바꿨다. 그룹 요약의 판단 규칙은
``test_review_inbox_identity_groups.py`` 가 잠근다 — 여기서는 왕복 수와, 승격된
후보가 검토함에서 빠지는 것만 본다.
"""
from __future__ import annotations

import unittest
from collections import Counter

from fastapi.testclient import TestClient

from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from services.application.app.analysis.compare import CompareAction
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.review_queue import (
    InMemoryReviewQueueRepository,
    ReviewQueueService,
)
from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
)
from services.application.app.indexing.service import (
    IndexSyncOutboxService,
    InMemoryIndexSyncRepository,
)
from services.application.app.main import create_app
from services.application.app.memory.models import PromotionMode
from services.application.app.memory.service import (
    InMemoryMemoryRepository,
    MemoryService,
)
from tests.auth_support import authenticate
from tests.test_review_inbox_window_scan import _Clock
from tests.test_review_inbox_identity_groups import (
    TestClient as _InboxClient,
    _open_group,
    _same_relation,
    _seed_candidate,
)


class _Counting:
    """저장소 프록시 — 메서드 호출을 이름별로 센다."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls: Counter[str] = Counter()

    def __getattr__(self, name):
        value = getattr(self._inner, name)
        if not callable(value) or name.startswith("_"):
            return value

        def counted(*args, **kwargs):
            self.calls[name] += 1
            return value(*args, **kwargs)

        return counted


class _PendingRunner:
    """job 을 접수만 시킨다 — 워커를 돌리지 않으므로 job 은 pending 으로 남는다."""

    analysis = None

    async def run_job(self, *, project_id, job_id):  # pragma: no cover - 안 돈다
        raise AssertionError("worker is not drained in these tests")


class ListRoundTripTest(unittest.TestCase):
    def _client(self, drafts_per_chapter: int):
        self.core_repo = _Counting(InMemoryCoreSotRepository())
        self.analysis_repo = _Counting(InMemoryAnalysisRepository())
        core_sot = CoreSotService(self.core_repo)
        analysis = AnalysisService(self.analysis_repo)
        app = create_app(core_sot, analysis_service=analysis,
                         analysis_runner=_PendingRunner())
        # 중복 요청 잠금(5초)을 우회한다 — 이 셀은 쿼터가 아니라 목록을 본다.
        authenticate(app)
        client = TestClient(app)
        pid = client.post("/projects", json={"name": "Novel"}).json()["id"]
        drafts = []
        for chapter_no in range(2):
            chapter = client.post(
                f"/projects/{pid}/chapters", json={"title": f"{chapter_no}장"}
            ).json()
            for i in range(drafts_per_chapter):
                drafts.append(client.post(
                    f"/projects/{pid}/drafts",
                    json={"title": f"{chapter_no}-{i}", "chapter_id": chapter["id"]},
                ).json()["id"])
        return client, pid, drafts

    def _seed_states(self, client, pid, drafts):
        """원고 0: 버전 없음 · 1: 저장만(job 없음) · 2: 최종 저장(job) ·
        3: 저장 뒤 최종 저장(최신 = job 있는 버전) · 4: 최종 저장 뒤 저장(최신 =
        job 없는 버전 — 이전 버전의 job 을 끌어오면 안 된다)."""
        def save(index, key):
            return client.post(
                f"/projects/{pid}/drafts/{drafts[index]}/versions",
                json={"raw_text": f"본문 {key}", "idempotency_key": key},
            ).json()

        def finalize(index, key):
            return client.post(
                f"/projects/{pid}/drafts/{drafts[index]}/finalize",
                json={"raw_text": f"본문 {key}", "idempotency_key": key},
            ).json()

        save(1, "s1")
        finals = {2: finalize(2, "f2")}
        save(3, "s3")
        finals[3] = finalize(3, "f3")
        finalize(4, "f4")
        finals[4] = save(4, "s4")
        return finals

    def _calls_for(self, path_of, drafts_per_chapter: int) -> Counter[str]:
        client, pid, drafts = self._client(drafts_per_chapter)
        self._seed_states(client, pid, drafts)
        self.core_repo.calls.clear()
        self.analysis_repo.calls.clear()
        response = client.get(path_of(pid))
        self.assertEqual(response.status_code, 200, response.text)
        return self.core_repo.calls + self.analysis_repo.calls

    def test_draft_list_round_trips_do_not_grow_with_drafts(self) -> None:
        small = self._calls_for(lambda pid: f"/projects/{pid}/drafts", 3)
        large = self._calls_for(lambda pid: f"/projects/{pid}/drafts", 6)
        self.assertEqual(small, large)

    def test_chapter_list_round_trips_do_not_grow_with_scenes(self) -> None:
        small = self._calls_for(lambda pid: f"/projects/{pid}/chapters", 3)
        large = self._calls_for(lambda pid: f"/projects/{pid}/chapters", 6)
        self.assertEqual(small, large)

    def test_lists_pair_each_draft_with_its_latest_version_and_job(self) -> None:
        client, pid, drafts = self._client(3)
        finals = self._seed_states(client, pid, drafts)
        listed = {
            d["id"]: d
            for d in client.get(f"/projects/{pid}/drafts").json()["drafts"]
        }
        scenes = {
            s["id"]: s
            for chapter in client.get(f"/projects/{pid}/chapters").json()["chapters"]
            for s in chapter["scenes"]
        }
        # 버전 없음 · job 없는 최신 버전 → 분석 상태 없음
        for index in (0, 1, 4):
            self.assertIsNone(listed[drafts[index]]["analysis_job_id"])
            self.assertIsNone(scenes[drafts[index]]["analysis_status"])
        self.assertIsNone(scenes[drafts[0]]["latest_snapshot_id"])
        self.assertIsNotNone(scenes[drafts[1]]["latest_snapshot_id"])
        self.assertEqual(scenes[drafts[4]]["latest_snapshot_id"],
                         finals[4]["snapshot"]["id"])
        # 최종 저장이 최신 버전 → 그 스냅샷의 job.
        for index in (2, 3):
            job = finals[index]["analysis_job"]
            snapshot = finals[index]["snapshot"]["id"]
            self.assertEqual(listed[drafts[index]]["analysis_job_id"], job["id"])
            self.assertEqual(listed[drafts[index]]["analysis_snapshot_id"], snapshot)
            self.assertEqual(scenes[drafts[index]]["latest_snapshot_id"], snapshot)
            self.assertEqual(scenes[drafts[index]]["analysis_snapshot_id"], snapshot)
            self.assertEqual(listed[drafts[index]]["analysis_status"], "pending")
        # 단건 조회와 목록 항목은 같은 값을 말한다.
        for draft_id in drafts:
            single = client.get(f"/projects/{pid}/drafts/{draft_id}").json()
            self.assertEqual(single, listed[draft_id])


class InboxRoundTripTest(unittest.TestCase):
    def _inbox(self, groups_count: int):
        self.repos = {
            "analysis": _Counting(InMemoryAnalysisRepository()),
            "memory": _Counting(InMemoryMemoryRepository()),
            "groups": _Counting(InMemoryCandidateIdentityGroupRepository()),
            "queue": _Counting(InMemoryReviewQueueRepository()),
        }
        analysis = AnalysisService(self.repos["analysis"])
        memory = MemoryService(self.repos["memory"])
        clock = _Clock()  # 분 단위 전진 — 그룹 수에 상한이 없다.
        groups = CandidateIdentityGroupService(self.repos["groups"], clock=clock)
        queue = ReviewQueueService(self.repos["queue"])
        app = create_app(
            service=CoreSotService(InMemoryCoreSotRepository()),
            analysis_service=analysis, memory_service=memory,
            index_sync_outbox=IndexSyncOutboxService(InMemoryIndexSyncRepository()),
            review_queue_service=queue,
            identity_group_service=groups,
        )
        client = _InboxClient(app)
        self._services = (analysis, memory, queue)
        pid = client.post("/projects", json={"name": "Novel"}).json()["id"]
        seeded = []
        for index in range(groups_count):
            pair = [
                _seed_candidate(
                    analysis, project_id=pid, logical_key=f"g{index}-{side}",
                    payload={"name": f"인물{index}", "observation": side},
                )
                for side in ("a", "b")
            ]
            _open_group(groups, pid, *pair)
            clock.advance()
            _same_relation(groups, pid, pair[0], pair[1], f"근거 {index}")
            # 그룹마다 열린 충돌 하나 — 정본 조회가 충돌마다 왕복하지 않아야 한다.
            canonical = memory.promote_candidate(
                project_id=pid, mode=PromotionMode.MANUAL,
                candidate=_seed_candidate(
                    analysis, project_id=pid, logical_key=f"g{index}-canon",
                    payload={"name": f"인물{index}", "observation": "정본"},
                ),
            ).memory
            queue.enqueue(
                project_id=pid, job_id=pair[0].job_id, candidate_id=pair[0].id,
                candidate_type=pair[0].candidate_type,
                action=CompareAction.CONFLICT, matched_memory_id=canonical.id,
                rationale="충돌",
            )
            seeded.extend(pair)
        promoted = _seed_candidate(
            analysis, project_id=pid, logical_key="promoted",
            payload={"name": "승격", "observation": "정본"},
        )
        memory.promote_candidate(
            project_id=pid, candidate=promoted, mode=PromotionMode.MANUAL,
        )
        return client, pid, seeded, promoted

    def _calls(self, groups_count: int, detail: bool,
               params: dict | None = None) -> Counter[str]:
        client, pid, seeded, _promoted = self._inbox(groups_count)
        for repo in self.repos.values():
            repo.calls.clear()
        path = f"/projects/{pid}/analysis/review-inbox"
        if detail:
            path += f"/{seeded[0].id}"
        response = client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        total: Counter[str] = Counter()
        for name, repo in self.repos.items():
            total.update({f"{name}.{k}": v for k, v in repo.calls.items()})
        return total

    def test_inbox_list_round_trips_do_not_grow_with_items(self) -> None:
        self.assertEqual(self._calls(2, detail=False), self._calls(5, detail=False))

    def test_inbox_page_round_trips_do_not_grow_with_the_inbox(self) -> None:
        # v1.9.10 창 스캔: 한 페이지(1항목)의 왕복은 검토함 전체 크기와
        # 무관하고(over-strict 축 — 창이 커지면 실패), 프로젝트 전체를 읽는
        # 메서드를 부르지 않는다(under-strict 축 — 전체 계산 v1.9.9 로 되돌리면
        # 왕복 수는 같아도 여기서 실패한다).
        small = self._calls(6, detail=False, params={"limit": 1})
        self.assertEqual(
            small, self._calls(30, detail=False, params={"limit": 1})
        )
        for detail in (False, True):
            calls = self._calls(30, detail=detail, params={"limit": 1})
            for whole_project in (
                "analysis.list_needs_review_candidates",
                "groups.list_project_members", "groups.list_relations",
                "groups.list_groups", "queue.list_open_for_project",
            ):
                self.assertNotIn(whole_project, calls, (detail, whole_project))

    def test_inbox_detail_round_trips_do_not_grow_with_items(self) -> None:
        self.assertEqual(self._calls(2, detail=True), self._calls(5, detail=True))

    def test_promoted_candidate_leaves_list_and_detail(self) -> None:
        client, pid, seeded, promoted = self._inbox(2)
        listed = client.get(f"/projects/{pid}/analysis/review-inbox").json()["items"]
        self.assertEqual(
            sorted(item["candidate_id"] for item in listed),
            sorted(candidate.id for candidate in seeded),
        )
        self.assertEqual(
            client.get(
                f"/projects/{pid}/analysis/review-inbox/{promoted.id}"
            ).status_code,
            404,
        )
        # 개요의 개수(SoT v1.9.9)도 승격 후보를 세지 않는다 — 목록과 같은 population.
        summary = client.get(
            f"/projects/{pid}/analysis/review-inbox/summary"
        ).json()
        self.assertEqual(summary["candidate_count"], len(seeded))
        # 목록은 충돌 수, 단건은 충돌 상세 — 자기 정본을 싣는다(일괄 조회가
        # 짝을 바꾸면 실패).
        self.assertEqual(sum(item["conflict_count"] for item in listed), 2)
        for candidate in seeded[::2]:
            conflicts = client.get(
                f"/projects/{pid}/analysis/review-inbox/{candidate.id}"
            ).json()["conflicts"]
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(
                conflicts[0]["matched_memory"]["payload"]["name"],
                candidate.payload["name"],
            )
        # 단건은 목록 항목과 같은 그룹 요약을 싣는다.
        detail = client.get(
            f"/projects/{pid}/analysis/review-inbox/{seeded[1].id}"
        ).json()
        listed_item = next(i for i in listed if i["candidate_id"] == seeded[1].id)
        self.assertIsNotNone(listed_item["identity_group"])
        self.assertEqual(detail["identity_group"], listed_item["identity_group"])

    def test_detail_pairs_each_conflict_with_its_own_canonical(self) -> None:
        client, pid, seeded, _promoted = self._inbox(1)
        analysis, memory, queue = self._services
        target = seeded[1]
        canonicals = {}
        for name in ("첫째", "둘째"):
            canonicals[name] = memory.promote_candidate(
                project_id=pid, mode=PromotionMode.MANUAL,
                candidate=_seed_candidate(
                    analysis, project_id=pid, logical_key=f"canon-{name}",
                    payload={"name": name, "observation": "정본"},
                ),
            ).memory
            # 항목 id 는 (job, 후보, action) 에서 나온다 — 재분석 job 마다 하나씩.
            queue.enqueue(
                project_id=pid, job_id=f"rerun-{name}", candidate_id=target.id,
                candidate_type=target.candidate_type,
                action=CompareAction.CONFLICT,
                matched_memory_id=canonicals[name].id, rationale=name,
            )
        # 다른 프로젝트의 정본을 가리키는 충돌 — 단건 get_memory 처럼 None.
        other = client.post("/projects", json={"name": "Other"}).json()["id"]
        foreign = memory.promote_candidate(
            project_id=other, mode=PromotionMode.MANUAL,
            candidate=_seed_candidate(
                analysis, project_id=other, logical_key="foreign",
                payload={"name": "남의 정본", "observation": "x"},
            ),
        ).memory
        queue.enqueue(
            project_id=pid, job_id="rerun-foreign", candidate_id=target.id,
            candidate_type=target.candidate_type, action=CompareAction.CONFLICT,
            matched_memory_id=foreign.id, rationale="남의 것",
        )
        conflicts = client.get(
            f"/projects/{pid}/analysis/review-inbox/{target.id}"
        ).json()["conflicts"]
        by_rationale = {c["rationale"]: c["matched_memory"] for c in conflicts}
        self.assertEqual(by_rationale["첫째"]["id"], canonicals["첫째"].id)
        self.assertEqual(by_rationale["둘째"]["id"], canonicals["둘째"].id)
        self.assertIsNone(by_rationale["남의 것"])


if __name__ == "__main__":
    unittest.main()
