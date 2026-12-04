"""분석 실행 비동기 잡(2026-12-04 브리프 D1~D6=A) — 실행 요청 저장소·워커 계약.

API 표면(202·조회·실패 얼굴)은 ``test_application_api.py`` 의 run 셀들이, 최종 저장은
``test_final_save_analysis.py`` 가 잠근다. 여기는 그 아래 두 층이다.

- 실행 요청 저장소: 인메모리와 Mongo 어댑터가 **같은 계약**을 지킨다(활성 요청 흡수·
  lease claim·claimed_at fencing·프로젝트 파기). Mongo 셀은 test-mongo(rs-test)가
  있을 때만 돈다.
- 워커: 중단 잡(D3=A), 판정 뒤 done(D2=A), 과금 조건(D6=A), 실행 자체의 실패.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from services.application.app.analysis.models import (
    AnalysisCandidateAction,
    AnalysisCandidateType,
    AnalysisJobFailureReason,
    AnalysisJobStatus,
    AnalysisProvenance,
    AnalysisRunCharge,
    AnalysisRunRequest,
    AnalysisRunStatus,
)
from services.application.app.analysis.run_worker import AnalysisRunJobRunner
from services.application.app.analysis.runner import AnalysisExtractionRunResult
from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from tests.test_final_save_analysis import _provider_call
from services.application.app.retry_policy import RetryCooldownActive

try:
    from pymongo import MongoClient
    from pymongo.errors import AutoReconnect, PyMongoError

    from services.application.app.analysis.mongo_repository import (
        MongoAnalysisRepository,
    )

    _PYMONGO_AVAILABLE = True
except ImportError:  # pragma: no cover - test shell without pymongo
    MongoClient = None
    AutoReconnect = PyMongoError = Exception
    MongoAnalysisRepository = None
    _PYMONGO_AVAILABLE = False

_MONGO_URI = os.environ.get(
    "CORE_SOT_TEST_MONGO_URI", "mongodb://localhost:27020/?replicaSet=rs-test"
)


def _mongo_available() -> bool:
    if not _PYMONGO_AVAILABLE:
        return False
    try:
        client = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        client.admin.command("ping")
        client.close()
        return True
    except PyMongoError:
        return False


_MONGO_AVAILABLE = _mongo_available()


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 4, 6, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _charge(confirmed: bool = False) -> AnalysisRunCharge:
    return AnalysisRunCharge(user_id="user-1", action="analysis_extract",
                             dedupe_key="job-key", confirmed=confirmed)


# --------------------------------------------------------------- 저장소 계약


class _RunStoreContract:
    """인메모리·Mongo 가 함께 지켜야 하는 실행 요청 저장 계약."""

    def make_repository(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def setUp(self):
        self.clock = _Clock()
        self.service = AnalysisService(self.make_repository(), clock=self.clock)
        self.job = self.service.create_job(
            project_id="p1", snapshot_id="s1", idempotency_key="k1").job

    def _request(self, job_id=None, project="p1", charge=None):
        return self.service.request_run(
            project_id=project, job_id=job_id or self.job.id, charge=charge)

    def test_round_trip_field_for_field(self):
        queued = self._request(charge=_charge(confirmed=True))
        self.assertEqual(
            self.service.get_run(project_id="p1", job_id=self.job.id), queued)
        self.assertEqual(queued.status, AnalysisRunStatus.QUEUED)
        self.assertEqual(queued.charge, _charge(confirmed=True))
        self.assertIsNone(
            self.service.get_run(project_id="p2", job_id=self.job.id))

    def test_an_active_request_absorbs_a_second_enqueue(self):
        # 같은 잡의 접수가 두 번 와도 실행은 하나다(이중 클릭·재방문 재접수).
        first = self._request(charge=_charge())
        self.clock.advance(5)
        second = self._request(charge=_charge(confirmed=True))
        self.assertEqual(second, first)
        claimed = self.service.claim_next_run(claim_timeout_seconds=60)
        self.assertEqual(claimed.job_id, self.job.id)
        self.assertEqual(self._request(), claimed)  # running 도 흡수한다

    def test_a_finished_request_is_replaced_by_a_new_enqueue(self):
        self._request()
        claimed = self.service.claim_next_run(claim_timeout_seconds=60)
        self.service.finish_run(claimed)
        self.clock.advance(5)
        fresh = self._request(charge=_charge())
        self.assertEqual(fresh.status, AnalysisRunStatus.QUEUED)
        self.assertEqual(fresh.queued_at, self.clock.now)

    def test_claim_takes_only_queued_or_lease_expired_requests(self):
        self._request()
        claimed = self.service.claim_next_run(claim_timeout_seconds=60)
        self.assertEqual(claimed.status, AnalysisRunStatus.RUNNING)
        # lease 안의 running 은 다른 claim 이 가로채지 않는다.
        self.clock.advance(59)
        self.assertIsNone(self.service.claim_next_run(claim_timeout_seconds=60))
        # lease 가 지나면 다시 집힌다(D3 의 재료) — claimed_at 이 새로 찍힌다.
        self.clock.advance(2)
        reclaimed = self.service.claim_next_run(claim_timeout_seconds=60)
        self.assertEqual(reclaimed.job_id, self.job.id)
        self.assertNotEqual(reclaimed.claimed_at, claimed.claimed_at)

    def test_a_late_finish_from_a_superseded_claim_is_dropped(self):
        # fencing: 가로채인 실행의 늦은 완료가 새 실행의 상태를 덮지 않는다.
        self._request()
        stale = self.service.claim_next_run(claim_timeout_seconds=60)
        self.clock.advance(61)
        current = self.service.claim_next_run(claim_timeout_seconds=60)
        self.service.finish_run(stale, error="internal_error")
        stored = self.service.get_run(project_id="p1", job_id=self.job.id)
        self.assertEqual(stored.status, AnalysisRunStatus.RUNNING)
        self.assertEqual(stored.claimed_at, current.claimed_at)
        self.service.finish_run(current)
        stored = self.service.get_run(project_id="p1", job_id=self.job.id)
        self.assertEqual(stored.status, AnalysisRunStatus.DONE)
        self.assertIsNone(stored.error)

    def test_claim_order_is_first_queued_first(self):
        other = self.service.create_job(
            project_id="p1", snapshot_id="s2", idempotency_key="k2").job
        self._request(job_id=other.id)
        self.clock.advance(1)
        self._request()
        first = self.service.claim_next_run(claim_timeout_seconds=60)
        self.assertEqual(first.job_id, other.id)

    def test_purge_removes_requests_of_only_that_project(self):
        other = self.service.create_job(
            project_id="p2", snapshot_id="s1", idempotency_key="k1").job
        self._request()
        self._request(job_id=other.id, project="p2")
        self.service.purge_project(project_id="p1")
        self.assertIsNone(self.service.repository.get_run(self.job.id))
        self.assertIsNotNone(
            self.service.get_run(project_id="p2", job_id=other.id))


class InMemoryRunStoreTest(_RunStoreContract, unittest.TestCase):
    def make_repository(self):
        return InMemoryAnalysisRepository()


@unittest.skipUnless(_MONGO_AVAILABLE, "test-mongo (rs-test) not reachable")
class MongoRunStoreLiveTest(_RunStoreContract, unittest.TestCase):
    """같은 계약을 실 Mongo 에서 잰다 — 원자적 claim·naive datetime 경계(_aware)."""

    def make_repository(self):
        self._client = MongoClient(_MONGO_URI, serverSelectionTimeoutMS=800)
        self._db_name = f"analysis_runs_test_{uuid.uuid4().hex}"
        self.addCleanup(self._client.close)
        self.addCleanup(self._client.drop_database, self._db_name)
        return MongoAnalysisRepository(self._client, db_name=self._db_name)

    def test_installs_run_indexes_for_purge_and_claim(self):
        indexes = self._client[self._db_name][
            "analysis_run_requests"].index_information()
        self.assertIn("analysis_run_requests_by_project", indexes)
        self.assertIn("analysis_run_requests_claim", indexes)


# --------------------------------------------------------------- 워커


class _Runner:
    """실제 runner 의 계약대로: 추출·저장 → succeeded → 판정 → 반환."""

    def __init__(self, analysis, *, provider_calls=1, fail=None, judge=None):
        self.analysis = analysis
        self.calls: list[str] = []
        self._provider_calls = provider_calls
        self._fail = fail
        self._judge = judge

    async def run_job(self, *, project_id, job_id):
        self.calls.append(job_id)
        for _ in range(self._provider_calls):
            await _provider_call()
        self.analysis.mark_job_running(project_id=project_id, job_id=job_id)
        if self._fail is not None:
            exc, mark = self._fail
            if mark:
                self.analysis.mark_job_failed(
                    project_id=project_id, job_id=job_id,
                    failure_reason=AnalysisJobFailureReason.PROVIDER_ERROR,
                    failure_detail=str(exc))
            raise exc
        task = self.analysis.create_task(
            project_id=project_id, job_id=job_id,
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION)
        recorded = self.analysis.record_candidate(
            project_id=project_id, task_id=task.id, logical_key="c:1",
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            action=AnalysisCandidateAction.CREATE,
            provenance=AnalysisProvenance.SOURCE_OBSERVED, confidence=0.9,
            source_ref_ids=("ref-1",), payload={"name": "Mina", "observation": "x"})
        succeeded = self.analysis.mark_job_succeeded(
            project_id=project_id, job_id=job_id)
        if self._judge is not None:
            await self._judge()
        return AnalysisExtractionRunResult(
            job=succeeded, candidates=(recorded.candidate,),
            job_idempotent_replay=False,
            candidate_idempotent_replays=(False,))


class AnalysisRunWorkerTest(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        self.analysis = AnalysisService(InMemoryAnalysisRepository(),
                                        clock=self.clock)
        self.job = self.analysis.create_job(
            project_id="p1", snapshot_id="s1", idempotency_key="k1").job
        self.charged: list[AnalysisRunRequest] = []

    def _worker(self, runner, **kwargs):
        return AnalysisRunJobRunner(
            analysis=self.analysis, runner=runner, llm_call_audit=None,
            charge=self.charged.append, claim_timeout_seconds=60, **kwargs)

    def _run(self, worker):
        return asyncio.run(worker.run_next())

    def _job(self):
        return self.analysis.get_job(project_id="p1", job_id=self.job.id)

    def _state(self):
        return self.analysis.get_run(project_id="p1", job_id=self.job.id)

    def test_a_successful_run_is_done_and_charged_once_with_the_intent(self):
        runner = _Runner(self.analysis)
        self.analysis.request_run(project_id="p1", job_id=self.job.id,
                                  charge=_charge(confirmed=True))
        result = self._run(self._worker(runner))
        self.assertEqual(result["status"], "done")
        self.assertEqual(self._job().status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(self._state().status, AnalysisRunStatus.DONE)
        self.assertEqual(len(self.charged), 1)
        # 요청이 받은 의도가 그대로 간다 — 확인된 재실행의 +1 이 워커까지 산다.
        self.assertEqual(self.charged[0].charge, _charge(confirmed=True))
        self.assertIsNone(self._run(self._worker(runner)))  # 할 일 없음

    def test_done_is_written_only_after_identity_judging(self):
        # D2=A: 잡은 추출 직후 succeeded 지만 판정이 도는 동안 요청은 running 이다.
        seen: list = []

        async def judge():
            seen.append((self._job().status, self._state().status))

        self.analysis.request_run(project_id="p1", job_id=self.job.id, charge=None)
        self._run(self._worker(_Runner(self.analysis, judge=judge)))
        self.assertEqual(
            seen, [(AnalysisJobStatus.SUCCEEDED, AnalysisRunStatus.RUNNING)])
        self.assertEqual(self._state().status, AnalysisRunStatus.DONE)

    def test_a_failed_analysis_is_done_on_the_job_and_not_charged(self):
        runner = _Runner(self.analysis,
                         fail=(RuntimeError("provider exploded"), True))
        self.analysis.request_run(project_id="p1", job_id=self.job.id,
                                  charge=_charge())
        self._run(self._worker(runner))
        state = self._state()
        self.assertEqual(state.status, AnalysisRunStatus.DONE)
        self.assertIsNone(state.error)  # 실패는 잡이 말한다
        self.assertEqual(self._job().failure_reason,
                         AnalysisJobFailureReason.PROVIDER_ERROR)
        self.assertEqual(self.charged, [])

    def test_a_success_without_a_provider_call_is_not_charged(self):
        # Q1-a=A 의 둘째 조건 — 워커에서도 provider 를 안 불렀으면 세지 않는다.
        self.analysis.request_run(project_id="p1", job_id=self.job.id,
                                  charge=_charge())
        self._run(self._worker(_Runner(self.analysis, provider_calls=0)))
        self.assertEqual(self._job().status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(self.charged, [])

    def test_an_interrupted_job_is_closed_not_rerun_and_retryable_at_once(self):
        # D3=A 양방향. under-strict: 다시 돌리면 runner.calls 가 늘고 판정이 반복된다.
        # over-strict: 쿨다운을 걸면 즉시 재시도가 429 로 막힌다.
        runner = _Runner(self.analysis)
        self.analysis.request_run(project_id="p1", job_id=self.job.id,
                                  charge=_charge())
        # 첫 워커가 잡을 running 으로 만든 뒤 사라졌다(재시작) — lease 만 남는다.
        self.analysis.claim_next_run(claim_timeout_seconds=60)
        self.analysis.mark_job_running(project_id="p1", job_id=self.job.id)
        self.clock.advance(61)

        self._run(self._worker(runner))

        job = self._job()
        self.assertEqual(runner.calls, [])
        self.assertEqual(job.status, AnalysisJobStatus.FAILED)
        self.assertEqual(job.failure_reason, AnalysisJobFailureReason.INTERRUPTED)
        self.assertIsNone(job.failed_at)
        self.assertEqual(self._state().status, AnalysisRunStatus.DONE)
        self.assertEqual(self.charged, [])
        retried = self.analysis.retry_failed_job(project_id="p1", job_id=self.job.id)
        self.assertEqual(retried.status, AnalysisJobStatus.PENDING)

    def test_an_ordinary_failure_still_has_the_retry_cooldown(self):
        # 위 셀의 짝: 쿨다운 면제는 interrupted 에만 있다.
        self.analysis.request_run(project_id="p1", job_id=self.job.id, charge=None)
        self._run(self._worker(_Runner(
            self.analysis, fail=(RuntimeError("boom"), True))))
        with self.assertRaises(RetryCooldownActive):
            self.analysis.retry_failed_job(project_id="p1", job_id=self.job.id)

    def test_a_failure_the_runner_could_not_record_is_the_request_error(self):
        # 표시 자체가 실패해 잡이 running 에 남으면, 요청이 그 사유를 갖고 done 이
        # 된다(워커 밖으로 흘리지 않는다). 잡은 다음 접수 때 interrupted 로 닫힌다.
        self.analysis.request_run(project_id="p1", job_id=self.job.id, charge=None)
        self._run(self._worker(_Runner(
            self.analysis, fail=(AutoReconnect("store lost"), False))))
        state = self._state()
        self.assertEqual(state.status, AnalysisRunStatus.DONE)
        expected = ("storage_unavailable" if _PYMONGO_AVAILABLE
                    else "internal_error")
        self.assertEqual(state.error, expected)
        self.assertEqual(self._job().status, AnalysisJobStatus.RUNNING)

    def test_a_pending_job_without_a_runner_is_named(self):
        self.analysis.request_run(project_id="p1", job_id=self.job.id, charge=None)
        self._run(self._worker(None))
        self.assertEqual(self._state().error, "runner_not_configured")
        self.assertEqual(self._job().status, AnalysisJobStatus.PENDING)

    def test_a_terminal_job_is_not_rerun_or_charged(self):
        self.analysis.mark_job_running(project_id="p1", job_id=self.job.id)
        self.analysis.mark_job_succeeded(project_id="p1", job_id=self.job.id)
        runner = _Runner(self.analysis)
        # 끝난 요청이 남아 있지 않은 옛 잡에 접수가 와도(직접 서비스 호출) 다시 안 돈다.
        self.analysis.repository.enqueue_run(AnalysisRunRequest(
            job_id=self.job.id, project_id="p1",
            status=AnalysisRunStatus.QUEUED, queued_at=self.clock.now,
            charge=_charge()))
        self._run(self._worker(runner))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.charged, [])
        self.assertEqual(self._state().status, AnalysisRunStatus.DONE)


class AnalysisRunApiStateTest(unittest.TestCase):
    """D2=A 를 HTTP 표면에서: 판정이 도는 동안 조회는 ``running`` 이다.

    under-strict: 조회가 잡 상태(이미 ``succeeded``)를 우선하면 판정 중에 ``done``
    과 후보 수를 내보내 사용자가 그룹이 안 묶인 검토함으로 간다(2026-12-04 사례).
    over-strict: 판정이 끝난 뒤에도 ``running`` 이면 마지막 단정이 문다.
    """

    def test_the_run_state_stays_running_until_judging_ends(self):
        from tests.auth_support import AuthenticatedTestClient
        from services.application.app.core_sot.service import (
            CoreSotService, InMemoryCoreSotRepository,
        )
        from services.application.app.main import create_app

        analysis = AnalysisService(InMemoryAnalysisRepository())
        seen: list[dict] = []
        holder: dict = {}

        async def judge():
            seen.append(holder["client"].get(holder["path"]).json())

        runner = _Runner(analysis, judge=judge)
        client = AuthenticatedTestClient(create_app(
            CoreSotService(InMemoryCoreSotRepository()),
            analysis_service=analysis, analysis_runner=runner))
        project = client.post("/projects", json={"name": "Novel"}).json()
        job = analysis.create_job(project_id=project["id"], snapshot_id="s1",
                                  idempotency_key="k1").job
        path = f"/projects/{project['id']}/analysis/jobs/{job.id}/run"
        holder.update(client=client, path=path)

        self.assertEqual(client.post(path).status_code, 202)
        asyncio.run(client.app.state.analysis_run_worker.run_next())

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["job"]["status"], "succeeded")
        self.assertEqual(seen[0]["status"], "running")
        self.assertIsNone(seen[0]["candidate_count"])
        done = client.get(path).json()
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["candidate_count"], 1)


class AnalysisRunChargerTest(unittest.TestCase):
    """D6=A: 워커의 차감 다리가 요청의 확인 여부를 원장까지 들고 간다.

    under-strict: ``confirmed`` 를 버리면 확인된 재실행이 같은 키의 기존 행에
    접혀 +1(G4=A)이 사라진다. over-strict: 확인 없는 재전송까지 새 행이 되면
    같은 요청이 두 번 과금된다.
    """

    def test_confirmed_intent_is_a_new_row_and_plain_resend_folds(self):
        from services.application.app.quota.enforcement import AnalysisRunCharger
        from tests.auth_support import TEST_USER
        from tests.test_quota_enforcement_api import _Clock as _QClock
        from tests.test_quota_enforcement_api import _enforcement, _rows

        enforcement, ledger = _enforcement(clock=_QClock())

        class _Members:
            def get_by_id(self, user_id):
                return TEST_USER if user_id == TEST_USER.id else None

        charger = AnalysisRunCharger(enforcement=enforcement, users=_Members())

        def run(confirmed):
            return AnalysisRunRequest(
                job_id="j1", project_id="p1", status=AnalysisRunStatus.DONE,
                queued_at=datetime(2026, 12, 4, tzinfo=UTC),
                charge=AnalysisRunCharge(
                    user_id=TEST_USER.id, action="analysis_extract",
                    dedupe_key="j1", confirmed=confirmed))

        charger.charge(run(False))
        charger.charge(run(False))
        self.assertEqual(len(_rows(ledger)), 1)
        charger.charge(run(True))
        self.assertEqual(len(_rows(ledger)), 2)


class AnalysisRunWorkerScriptTest(unittest.TestCase):
    def test_one_shot_prints_the_pass_result(self):
        from scripts.analysis_run_worker import main

        class _Worker:
            async def run_next(self):
                return {"job_id": "j1", "status": "done", "error": None}

        out = io.StringIO()
        self.assertEqual(main([], build_fn=_Worker, stdout=out), 0)
        self.assertEqual(json.loads(out.getvalue())["result"]["job_id"], "j1")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
