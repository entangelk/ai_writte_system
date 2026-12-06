"""목록 API 의 저장소 왕복이 원고 수에 비례하지 않는다(v1.9.8).

600화 코퍼스 복제본에서 원고 목록 하나가 Mongo 를 ~4,200번 왕복했다(원고마다
프로젝트·장 목록·원고·버전·job 조회). 왕복 한 번이 ~0.6ms 라 화수에 비례해
초 단위가 됐다. 저장소 호출 횟수는 Mongo 왕복 횟수와 같으므로 in-memory 저장소의
호출을 세어 잠근다.

- under-strict: 원고별 조회가 다시 생기면 원고 2개와 6개의 호출 수가 달라져 실패.
- over-strict: 일괄 조회로 바꾸며 최신 버전·분석 상태를 잘못 짝지으면(버전 없는
  원고, 버전이 둘인 원고, job 없는 버전) 내용 셀이 실패.
"""
from __future__ import annotations

import unittest
from collections import Counter

from fastapi.testclient import TestClient

from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
)
from services.application.app.main import create_app
from tests.auth_support import authenticate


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


if __name__ == "__main__":
    unittest.main()
