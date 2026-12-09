"""최종 저장 endpoint의 S1~S13 회귀 셀 — 분석 접수 계약(2026-12-04 브리프 D5=A).

종전에는 이력 프로브(``docs/verifications/2026-09-01/repro_final_save_flow.py``)를
그대로 돌렸다. 그 프로브는 **동기 분석** 계약(finalize 응답 안에서 runner 가 끝남)을
잠근 그때의 기록이라 고치지 않고 남겨 두고, 같은 13 시나리오를 새 계약으로 여기 옮긴다:
저장은 동기, 분석은 접수만 하고 워커(``app.state.analysis_run_worker``)가 끝낸다.

under-strict: dedupe·저장·marker·분석 접수·재시도 중 하나라도 깨지면 해당 셀이
실패한다. over-strict: final 뒤 일반 저장·수동 분석·보관/없는 draft의 정상 경계를
더 조이면 해당 셀이 실패한다.
"""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from services.application.app.analysis.models import (
    AnalysisCandidateAction,
    AnalysisCandidateType,
    AnalysisJobFailureReason,
    AnalysisProvenance,
)
from services.application.app.analysis.runner import AnalysisExtractionRunResult
from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from services.application.app.api.dependencies import (
    require_authenticated_user,
    require_project_owner,
)
from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
)
from services.application.app.main import create_app
from tests.auth_support import TEST_USER


class _SucceedingRunner:
    def __init__(self, on_run=None):
        self.analysis = None
        self.calls: list[str] = []
        self._on_run = on_run

    async def run_job(self, *, project_id, job_id):
        self.calls.append(job_id)
        if self._on_run is not None:
            await self._on_run()
        running = self.analysis.mark_job_running(
            project_id=project_id, job_id=job_id)
        task = self.analysis.create_task(
            project_id=project_id, job_id=running.id,
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION)
        recorded = self.analysis.record_candidate(
            project_id=project_id, task_id=task.id,
            logical_key="character:min-a",
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            action=AnalysisCandidateAction.CREATE,
            provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=0.9, source_ref_ids=("source-ref-1",),
            payload={"name": "Mina", "observation": "Keeps a hidden notebook."})
        succeeded = self.analysis.mark_job_succeeded(
            project_id=project_id, job_id=job_id)
        return AnalysisExtractionRunResult(
            job=succeeded, candidates=(recorded.candidate,),
            job_idempotent_replay=False,
            candidate_idempotent_replays=(recorded.idempotent_replay,))


class _ExplodingRunner:
    """실제 runner 처럼 실패를 mark_job_failed 로 남기고 다시 올린다."""

    def __init__(self):
        self.analysis = None
        self.calls: list[str] = []

    async def run_job(self, *, project_id, job_id):
        self.calls.append(job_id)
        self.analysis.mark_job_running(project_id=project_id, job_id=job_id)
        self.analysis.mark_job_failed(
            project_id=project_id, job_id=job_id,
            failure_reason=AnalysisJobFailureReason.PROVIDER_ERROR,
            failure_detail="provider exploded")
        raise RuntimeError("provider exploded")


def _make_client(runner, **app_kwargs):
    core_sot = CoreSotService(InMemoryCoreSotRepository())
    analysis = AnalysisService(InMemoryAnalysisRepository())
    if runner is not None:
        runner.analysis = analysis
    app = create_app(core_sot, analysis_service=analysis,
                     analysis_runner=runner, **app_kwargs)
    # 인증 경계만 우회한다. enforce_quota 는 실제로 돈다(종전 프로브와 같은 이유).
    app.dependency_overrides[require_authenticated_user] = lambda: TEST_USER
    app.dependency_overrides[require_project_owner] = lambda: None
    client = TestClient(app, raise_server_exceptions=False)
    project = client.post("/projects", json={"name": "Novel"}).json()
    chapter = client.post(
        f"/projects/{project['id']}/chapters", json={"title": "1장"}).json()
    draft = client.post(
        f"/projects/{project['id']}/drafts",
        json={"title": "Episode 1", "chapter_id": chapter["id"]}).json()
    return client, project["id"], draft["id"], analysis


def _drain(client) -> None:
    worker = client.app.state.analysis_run_worker
    while asyncio.run(worker.run_next()) is not None:
        pass


def _finalize(client, pid, did, text, key, **kwargs):
    return client.post(
        f"/projects/{pid}/drafts/{did}/finalize",
        json={"raw_text": text, "idempotency_key": key}, **kwargs)


def test_s1_s2_finalize_saves_now_and_analyses_in_the_worker() -> None:
    runner = _SucceedingRunner()
    client, pid, did, _analysis = _make_client(runner)

    response = _finalize(client, pid, did, "민아는 밤에 일기를 쓴다.", "final-key-1")
    body = response.json()
    # S1 — 저장은 응답 안에서 끝나고, 분석은 접수만 됐다(D5=A).
    assert response.status_code == 200
    assert set(body) == {"draft_version", "snapshot", "analysis_job",
                         "analysis_error", "idempotent_replay"}
    assert body["idempotent_replay"] is False
    assert body["analysis_job"]["status"] == "pending"
    assert body["analysis_error"] is None
    assert runner.calls == []
    snapshot_id = body["snapshot"]["id"]
    job_id = body["analysis_job"]["id"]
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["finalized_snapshot_id"] is None
    assert draft["finalized_at"] is None
    assert draft["analysis_status"] == "pending"
    assert draft["analysis_snapshot_id"] == snapshot_id
    queued = client.get(f"/projects/{pid}/analysis/jobs/{job_id}/run").json()
    assert queued["status"] == "queued"

    _drain(client)
    assert runner.calls == [job_id]
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["analysis_status"] == "succeeded"
    assert draft["finalized_snapshot_id"] == snapshot_id
    state = client.get(f"/projects/{pid}/analysis/jobs/{job_id}/run").json()
    assert state["status"] == "done"
    assert state["job"]["status"] == "succeeded"
    assert state["candidate_count"] == 1

    # S2 — 같은 키 재전송(잠금 창 안이라 확인 헤더)은 저장을 재생하고 분석을
    # 다시 접수하지 않는다.
    again = _finalize(client, pid, did, "다른 본문을 보내도", "final-key-1",
                      headers={"X-Confirm-Duplicate": "1"})
    assert again.status_code == 200
    assert again.json()["idempotent_replay"] is True
    assert again.json()["snapshot"]["id"] == snapshot_id
    _drain(client)
    assert runner.calls == [job_id]


def test_finalizing_identical_text_reuses_latest_version_and_successful_job() -> None:
    """Reanalyzing unchanged text or reusing the wrong snapshot both fail."""
    runner = _SucceedingRunner()
    client, pid, did, analysis = _make_client(runner)
    for index, text in enumerate(("기존 본문", "바꾼 본문")):
        saved = client.post(
            f"/projects/{pid}/drafts/{did}/versions",
            json={"raw_text": text, "idempotency_key": f"save-{index}"},
        ).json()
        snapshot_id = saved["snapshot"]["id"]
        job = analysis.create_job(
            project_id=pid, snapshot_id=snapshot_id,
            idempotency_key=f"analyze:{snapshot_id}",
        ).job
        analysis.mark_job_running(project_id=pid, job_id=job.id)
        analysis.mark_job_succeeded(project_id=pid, job_id=job.id)
    result = _finalize(client, pid, did, "바꾼 본문", "final-key").json()
    assert result["draft_version"] == {
        key: saved["draft_version"][key]
        for key in ("id", "snapshot_id", "version_number")
    }
    assert result["analysis_job"]["id"] == job.id
    assert analysis.get_run(project_id=pid, job_id=job.id) is None
    assert client.get(f"/projects/{pid}/drafts/{did}").json()["finalized_snapshot_id"] == snapshot_id
    _drain(client)
    assert runner.calls == []


def test_finalization_joins_existing_analysis_and_confirms_the_requested_version() -> None:
    """Parallel analysis must coalesce, and newer ordinary saves keep their own state."""
    runner = _SucceedingRunner()
    client, pid, did, analysis = _make_client(runner)
    path = f"/projects/{pid}/drafts/{did}"
    first = client.post(f"{path}/versions", json={
        "raw_text": "확정할 본문", "idempotency_key": "save-1",
    }).json()
    snapshot_id = first["snapshot"]["id"]
    job = analysis.create_job(
        project_id=pid, snapshot_id=snapshot_id,
        idempotency_key=f"analyze:{snapshot_id}",
    ).job
    manual = analysis.request_run(project_id=pid, job_id=job.id, charge=None)
    final = _finalize(client, pid, did, "확정할 본문", "final-key").json()
    assert final["snapshot"]["id"] == snapshot_id
    assert final["analysis_job"]["id"] == job.id
    assert analysis.get_run(project_id=pid, job_id=job.id) == manual
    assert client.get(path).json()["finalized_snapshot_id"] is None

    newer = client.post(f"{path}/versions", json={
        "raw_text": "추가 편집", "idempotency_key": "save-2",
    }).json()
    _drain(client)
    assert runner.calls == [job.id]
    draft = client.get(path).json()
    assert draft["finalized_snapshot_id"] == snapshot_id
    assert draft["analysis_status"] is None
    versions = client.get(f"{path}/versions").json()["versions"]
    assert {version["snapshot_id"] for version in versions} == {
        snapshot_id, newer["snapshot"]["id"],
    }


def test_changed_body_gets_new_analysis_even_when_latest_save_is_already_analyzed() -> None:
    runner = _SucceedingRunner()
    client, pid, did, analysis = _make_client(runner)
    saved = client.post(f"/projects/{pid}/drafts/{did}/versions", json={
        "raw_text": "분석한 본문", "idempotency_key": "save-1",
    }).json()
    old_id = saved["snapshot"]["id"]
    old_job = analysis.create_job(
        project_id=pid, snapshot_id=old_id, idempotency_key=f"analyze:{old_id}",
    ).job
    analysis.mark_job_running(project_id=pid, job_id=old_job.id)
    analysis.mark_job_succeeded(project_id=pid, job_id=old_job.id)
    result = _finalize(client, pid, did, "분석한 본문에 새 문장.", "final-key").json()
    assert result["snapshot"]["id"] != old_id
    assert result["draft_version"]["version_number"] == 2
    assert result["analysis_job"]["status"] == "pending"
    _drain(client)
    assert runner.calls == [result["analysis_job"]["id"]]
    assert client.get(f"/projects/{pid}/drafts/{did}").json()["finalized_snapshot_id"] == result["snapshot"]["id"]


def test_s3_to_s5_and_s8_to_s11_and_s13_boundaries_are_unchanged() -> None:
    runner = _SucceedingRunner()
    client, pid, did, _analysis = _make_client(runner)
    body = _finalize(client, pid, did, "민아는 밤에 일기를 쓴다.", "final-key-1").json()
    snapshot_id = body["snapshot"]["id"]
    version_id = body["draft_version"]["id"]
    _drain(client)

    # S3 — 이미 final 인 원고의 새 키 재최종은 409.
    refinal = _finalize(client, pid, did, "다른 결말.", "final-key-3",
                        headers={"X-Confirm-Duplicate": "1"})
    assert refinal.status_code == 409

    # S4 — final 뒤 일반 저장은 허용되고, 새 snapshot 에는 분석이 없다.
    saved = client.post(
        f"/projects/{pid}/drafts/{did}/versions",
        json={"raw_text": "민아는 밤에 일기를 쓴다. 그리고 잠든다.",
              "idempotency_key": "save-4"})
    assert saved.status_code == 200
    new_snapshot = saved.json()["draft_version"]["snapshot_id"]
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["finalized_snapshot_id"] == snapshot_id
    assert draft["analysis_status"] is None
    assert draft["analysis_snapshot_id"] is None

    # S5 — 최신 snapshot 의 수동 분석이 상태를 넘긴다(접수 → 워커).
    job = client.post(
        f"/projects/{pid}/analysis/jobs",
        json={"snapshot_id": new_snapshot,
              "idempotency_key": f"analyze:{new_snapshot}"}).json()["job"]
    assert client.post(
        f"/projects/{pid}/analysis/jobs/{job['id']}/run").status_code == 202
    _drain(client)
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["analysis_status"] == "succeeded"
    assert draft["analysis_snapshot_id"] == new_snapshot

    # S8 — final snapshot 의 모든 블록에 source ref 가 있다.
    detail = client.get(
        f"/projects/{pid}/drafts/{did}/versions/{version_id}").json()
    refs = client.get(
        f"/projects/{pid}/snapshots/{snapshot_id}/source-refs").json()
    covered = {(r["start_offset"], r["end_offset"]) for r in refs["source_refs"]}
    missing = [(b["start_offset"], b["end_offset"]) for b in detail["blocks"]
               if b["start_offset"] < b["end_offset"]
               and (b["start_offset"], b["end_offset"]) not in covered]
    assert missing == []

    # S9 — 상한 초과 본문은 일반 저장과 같은 얼굴(422)로 거절된다.
    oversized = "가" * 8001
    final_too_long = _finalize(client, pid, did, oversized, "final-key-9",
                               headers={"X-Confirm-Duplicate": "1"})
    save_too_long = client.post(
        f"/projects/{pid}/drafts/{did}/versions",
        json={"raw_text": oversized, "idempotency_key": "save-key-9"})
    assert final_too_long.status_code == save_too_long.status_code == 422

    # S11 — 활동 로그에 draft_finalized 행이 남는다.
    feed = client.get(f"/projects/{pid}/activity").json()
    entries = feed.get("events", feed.get("entries", feed))
    assert "draft_finalized" in [e.get("action") for e in entries]

    # S13 — 없는 draft 는 404.
    assert _finalize(client, pid, "nope", "x", "final-key-13",
                     headers={"X-Confirm-Duplicate": "1"}).status_code == 404

    # S10 — 보관 프로젝트는 409.
    client10, pid10, did10, _ = _make_client(_SucceedingRunner())
    client10.delete(f"/projects/{pid10}")
    assert _finalize(client10, pid10, did10, "보관된 장면.",
                     "final-key-10").status_code == 409


def test_s6_s12_runner_failure_is_analysis_state_and_retryable() -> None:
    class FailsFirstRunner(_SucceedingRunner):
        async def run_job(self, *, project_id, job_id):
            job = self.analysis.get_job(project_id=project_id, job_id=job_id)
            if job.retry_count == 0:
                failure = _ExplodingRunner()
                failure.analysis = self.analysis
                return await failure.run_job(project_id=project_id, job_id=job_id)
            return await super().run_job(project_id=project_id, job_id=job_id)

    runner = FailsFirstRunner()
    client, pid, did, analysis = _make_client(runner)
    response = _finalize(client, pid, did, "결말이 무너진다.", "final-key-6")
    body = response.json()
    # S6 — 저장 성공은 분석 실패와 무관하게 200 이다. 실패는 워커 뒤 잡이 말한다.
    assert response.status_code == 200
    assert body["analysis_error"] is None
    assert body["analysis_job"]["status"] == "pending"
    job_id = body["analysis_job"]["id"]
    _drain(client)
    state = client.get(f"/projects/{pid}/analysis/jobs/{job_id}/run").json()
    assert state["status"] == "done"
    assert state["error"] is None
    assert state["job"]["status"] == "failed"
    assert state["job"]["failure_reason"] == "provider_error"
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["finalized_snapshot_id"] is None
    assert draft["analysis_status"] == "failed"

    # S12 — 실패 잡은 수동 재시도 문으로 다시 pending 이 된다(쿨다운 경과 후).
    failed = analysis.repository.get_job(job_id)
    analysis.repository.update_job(replace(
        failed, failed_at=datetime.now(UTC) - timedelta(seconds=61)))
    retried = client.post(f"/projects/{pid}/analysis/jobs/{job_id}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"
    # 재시도 직후의 실행 조회는 "아직 접수 전"이다 — 끝난 옛 요청을 보이지 않는다.
    assert client.get(
        f"/projects/{pid}/analysis/jobs/{job_id}/run").json()["status"] is None
    assert client.post(f"/projects/{pid}/analysis/jobs/{job_id}/run").status_code == 202
    _drain(client)
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["finalized_snapshot_id"] == body["snapshot"]["id"]
    assert runner.calls == [job_id]


def test_s7_unconfigured_runner_keeps_the_save_and_names_the_runner() -> None:
    client, pid, did, analysis = _make_client(None)
    response = _finalize(client, pid, did, "또 다른 결말.", "final-key-7")
    body = response.json()
    assert response.status_code == 200
    assert body["analysis_job"]["status"] == "pending"
    assert "runner" in (body["analysis_error"] or "")
    # 접수하지 않았다 — 워커가 집을 것이 없다.
    assert analysis.get_run(
        project_id=pid, job_id=body["analysis_job"]["id"]) is None
    draft = client.get(f"/projects/{pid}/drafts/{did}").json()
    assert draft["finalized_snapshot_id"] is None


def test_the_worker_charges_the_finalize_under_its_own_literal_and_key() -> None:
    """D6=A 양방향: 접수(200)는 안 세고, 워커 성공은 ``draft_finalize``·요청 키로 센다.

    under-strict: 요청 경로가 세면 첫 단정, 워커가 리터럴을 ``analysis_extract`` 로
    바꾸면 셋째 단정이 실패한다. over-strict: 워커가 안 세면 둘째가 실패한다.
    """
    from services.application.app.quota.enforcement import AnalysisRunCharger
    from tests.test_quota_enforcement_api import _Clock, _enforcement, _rows

    enforcement, ledger = _enforcement(clock=_Clock())
    client, pid, did, _analysis = _make_client(
        _SucceedingRunner(on_run=_provider_call),
        quota_enforcement_service=enforcement)

    class _Members:
        def get_by_id(self, user_id):
            return TEST_USER if user_id == TEST_USER.id else None

    client.app.state.analysis_run_worker._charge = AnalysisRunCharger(
        enforcement=enforcement, users=_Members()).charge
    assert _finalize(client, pid, did, "민아.", "final-key-b").status_code == 200
    assert _rows(ledger) == []
    _drain(client)
    rows = _rows(ledger)
    assert len(rows) == 1
    assert (rows[0].action, rows[0].dedupe_key) == ("draft_finalize", "final-key-b")


async def _provider_call() -> None:
    """runner 안에서 instrumented provider 를 한 번 부른다(과금·관측의 재료)."""
    from services.application.app.observability.llm_call_audit import LlmCallSite
    from services.application.app.observability.llm_call_scope import ObservedProvider
    from tests.test_quota_enforcement_api import _FakeProvider, _ProviderRequest

    await ObservedProvider(
        _FakeProvider(content="{}"), call_site=LlmCallSite.ANALYSIS_EXTRACTOR,
    ).generate(_ProviderRequest())


class FinalizeAnalysisIsObservedTest(unittest.TestCase):
    """B2 관측 요구(draft_finalize): 최종 저장의 분석 호출이 감사에 남는다.

    종전 셀은 finalize route 본문의 ``llm_call_scope(`` 문자열을 봤다. 2026-12-04
    (D5=A)부터 scope 는 워커가 열므로, 요청을 구동해 감사 저장소를 읽는다.
    """

    def test_the_worker_records_the_finalize_analysis_under_the_job(self) -> None:
        from services.application.app.observability.llm_call_audit import (
            InMemoryLlmCallAuditRepository,
            LlmCallAuditService,
        )

        audit = LlmCallAuditService(InMemoryLlmCallAuditRepository())
        client, pid, did, _analysis = _make_client(
            _SucceedingRunner(on_run=_provider_call),
            llm_call_audit_service=audit)
        body = _finalize(client, pid, did, "민아.", "final-key-o").json()
        assert audit.list_calls(pid) == ()
        _drain(client)
        calls = audit.list_calls(pid)
        assert len(calls) == 1
        assert calls[0].correlation_id == body["analysis_job"]["id"]


def test_d5_a_keeps_analysis_failure_inside_a_200_payload() -> None:
    """D5=A: final은 quota face만 선언하고 502 partial은 되살리지 않는다.

    under-strict: 502 선언을 되돌리면 실패한다. over-strict: quota 얼굴 402/429를
    제거하면 실패한다.
    """
    route = next(
        item for item in create_app().routes
        if isinstance(item, APIRoute)
        and item.path == "/projects/{project_id}/drafts/{draft_id}/finalize"
        and "POST" in item.methods
    )
    assert 502 not in route.responses
    assert {402, 429}.issubset(route.responses)
