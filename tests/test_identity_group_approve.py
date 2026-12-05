"""정체성 그룹 승인 액션(정체성 그룹 Slice 5).

계약(`pending-candidate-identity-grouping-implementation-phases.md` Slice 5 +
착수 브리프 `pending-candidate-identity-grouping-slice5-approval-orchestration-decisions.md`
D1=A·D2=A·D3=A·D4=A, 오너 2026-09-04):
- ``POST /projects/{pid}/analysis/review-inbox/groups/{group_id}/approve`` 는 owner만
  실행한다(401/403은 전수 행렬이 잠근다 — 이 파일은 도메인 동작만 본다).
- **D1=A** — 요청 body ``{"expected_revision": N}``. revision이 멱등 key를 겸한다:
  같은 revision 재전송은 replay/이어가기, 그룹 현재 revision과의 불일치는 409(detail에
  현재 revision).
- **그룹의 첫 eligible 후보가 canonical이 된다**(승격 = 개별 confirm 경로 그대로).
  나머지는 **그룹 canonical을 강제 대상**으로 compare judge에 넣어
  update/add_evidence/no_change/conflict로 수렴한다 — scope matcher를 다시 돌리지
  않으므로 두 번째 canonical이 만들어지지 않는다(canonical 중복 생성 방지).
- **각 member step은 pending|applied|conflict|failed|skipped 와 결과 memory/version
  id를 저장**한다(신규 approval 상태 저장). 재시도는 applied step을 재실행하지 않는다.
- **D2=A** — applied(update·add_evidence·no_change) 멤버는 confirmed 전이 +
  de-index + 대기열 resolve(개별 confirm과 같은 부수효과). conflict 멤버는
  needs_review 잔류 + 검토 대기열 적재.
- **D3=A** — 그룹·멤버·relation 행은 바꾸지 않는다(거절과 대칭).
- **D4=A** — 판정 실패(ProviderError·parse 거부)는 그 step=failed·패스 종료.
  응답은 200에 step 상태 노출(부분 실패는 사람이 이해 — Slice 6 전제).
- **활동 로그는 그룹 행 1줄**(Slice 4 A안에 묶임) — ``identity_group_approved``·
  ``after``="applied=N, conflict=M, skipped=K", 변경≥1일 때만.

양방향 회귀:
- under-strict: 멤버를 confirmed로 만들지 않거나, 두 번째 canonical을 만들거나,
  applied step을 재실행하거나, 행을 남기지 않으면 재실패.
- over-strict: terminal 멤버를 409로 막거나, conflict 멤버를 confirmed로 만들거나,
  변경이 없는데 행을 남기면 재실패.
"""

import asyncio
import json
import unittest
from datetime import UTC, datetime

import httpx
from pymongo.errors import PyMongoError

from services.application.app.analysis.compare import CompareAction, JudgeResult
from services.application.app.analysis.compare_judge import (
    TerminalJsonCompareJudge,
    seed_analysis_compare_template,
)
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityGroupStatus,
    IdentityRelationVerdict,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.identity_group_approvals import (
    CandidateIdentityGroupApproval,
    CandidateIdentityGroupApprovalService,
    GroupApprovalStep,
    GroupApprovalStepStatus,
    InMemoryCandidateIdentityGroupApprovalRepository,
)
from services.application.app.analysis.models import (
    AnalysisCandidateAction,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.analysis.prompt_templates import (
    InMemoryPromptTemplateRepository,
    PromptTemplateService,
)
from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
)
from services.application.app.analysis.review_queue import (
    InMemoryReviewQueueRepository,
    ReviewQueueService,
)
from services.application.app.analysis.compare import AnalysisCompareService
from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
)
from services.application.app.indexing.models import IndexSyncEvent
from services.application.app.indexing.service import (
    IndexSyncOutboxService,
    InMemoryIndexSyncRepository,
)
from services.application.app.main import create_app
from services.application.app.memory.service import (
    InMemoryMemoryRepository,
    MemoryService,
)
from services.application.app.observability.llm_call_audit import (
    InMemoryLlmCallAuditRepository,
    LlmCallAuditService,
    LlmCallSite,
)
from services.llm_gateway.app.errors import ProviderError, ProviderErrorCode
from tests.auth_support import authenticate
from tests.test_llm_call_sites import _observed

CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
QUESTION = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION


class _FixedClock:
    """시각을 한 칸씩 전진 — 멤버 added_at 순서를 잰다(Slice 4 셀과 같은 함정 방어)."""

    def __init__(self) -> None:
        self._ticks = iter(range(0, 300, 10))
        self.now = datetime(2026, 9, 4, 10, next(self._ticks), tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self) -> None:
        self.now = datetime(2026, 9, 4, 10, next(self._ticks), tzinfo=UTC)


class _ScriptedJudge:
    """스크립트 순서대로 판정하고 (candidate_id, memory_id) 호출을 기록한다.

    스크립트 항목이 Exception이면 그대로 던진다(provider/parse 실패 축).
    """

    def __init__(self, *results) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, str]] = []

    async def judge(self, *, candidate, memory):
        self.calls.append((candidate.id, memory.id))
        item = self.results.pop(0) if self.results else JudgeResult(
            CompareAction.NO_CHANGE, "default"
        )
        if isinstance(item, Exception):
            raise item
        return item


def _update(rationale="값이 바뀌었다"):
    return JudgeResult(CompareAction.UPDATE, rationale)


def _add_evidence(rationale="같은 값, 새 출처"):
    return JudgeResult(CompareAction.ADD_EVIDENCE, rationale)


def _no_change(rationale="더할 것이 없다"):
    return JudgeResult(CompareAction.NO_CHANGE, rationale)


def _conflict(rationale="다른 인물일 수 있다"):
    return JudgeResult(CompareAction.CONFLICT, rationale)


def _gateway_down():
    return ProviderError(
        code=ProviderErrorCode.UNAVAILABLE,
        message="gateway is unavailable",
        retryable=True,
        provider="llm_gateway",
    )


class _FlakyApprovalRepository:
    """save가 N번째 호출에 PyMongoError — mid-loop 스토리지 장애 주입(Slice 4 H1 이관)."""

    def __init__(self, inner, *, fail_on: int) -> None:
        self._inner = inner
        self._fail_on = fail_on
        self.saves = 0

    def save(self, approval):
        self.saves += 1
        if self.saves == self._fail_on:
            raise PyMongoError("approval store unreachable")
        self._inner.save(approval)

    def get(self, project_id, group_id):
        return self._inner.get(project_id, group_id)

    def __getattr__(self, name):
        # 잡 메서드(enqueue_job·claim_next_job·finish_job·get_job)는 그대로 통과.
        return getattr(self._inner, name)

    def purge_project(self, project_id):
        self._inner.purge_project(project_id)


class TestClient:
    __test__ = False

    def __init__(self, app):
        authenticate(app)
        self._app = app

    def get(self, path, **kwargs):
        return self._request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self._request("POST", path, **kwargs)

    def _request(self, method, path, **kwargs):
        async def send():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(send())


def _build(judge=None, *, audit=None, approval_repository=None):
    core_sot = CoreSotService(InMemoryCoreSotRepository())
    analysis = AnalysisService(InMemoryAnalysisRepository())
    memory = MemoryService(InMemoryMemoryRepository())
    queue = ReviewQueueService(InMemoryReviewQueueRepository())
    index_repo = InMemoryIndexSyncRepository()
    clock = _FixedClock()
    groups = CandidateIdentityGroupService(
        InMemoryCandidateIdentityGroupRepository(), clock=clock
    )
    repository = approval_repository or InMemoryCandidateIdentityGroupApprovalRepository()
    approvals = CandidateIdentityGroupApprovalService(repository)
    compare = AnalysisCompareService(memory_service=memory, judge=judge)
    app = create_app(
        service=core_sot, analysis_service=analysis, memory_service=memory,
        index_sync_outbox=IndexSyncOutboxService(index_repo),
        review_queue_service=queue,
        identity_group_service=groups,
        identity_group_approval_service=approvals,
        compare_service=compare,
        llm_call_audit_service=audit,
    )
    client = TestClient(app)
    project_id = client.post("/projects", json={"name": "Novel"}).json()["id"]
    return {
        "client": client, "analysis": analysis, "memory": memory, "groups": groups,
        "approvals": approvals, "queue": queue, "compare": compare,
        "index_repo": index_repo, "clock": clock, "project_id": project_id,
    }


def _seed_candidate(analysis, *, project_id, logical_key, payload=None,
                    candidate_type=CHARACTER):
    job = analysis.create_job(
        project_id=project_id, snapshot_id="snapshot-1",
        idempotency_key=f"run-{logical_key}",
    ).job
    task = analysis.create_task(
        project_id=project_id, job_id=job.id, candidate_type=candidate_type
    )
    return analysis.record_candidate(
        project_id=project_id, task_id=task.id, logical_key=logical_key,
        candidate_type=candidate_type, action=AnalysisCandidateAction.CREATE,
        provenance=AnalysisProvenance.SOURCE_OBSERVED, confidence=0.5,
        source_ref_ids=(f"source-{logical_key}",),
        payload=payload or {"name": "Ariel", "observation": "brave"},
    ).candidate


def _open_group(groups, project_id, *candidates, candidate_type=CHARACTER):
    group = groups.create_group(project_id, candidate_type)
    for candidate in candidates:
        groups.add_member(
            project_id=project_id, group_id=group.group_id,
            candidate_id=candidate.id, candidate_type=candidate_type,
        )
    return group


#: 워커 쪽에서만 드러나는 실패 사유 → 동기 시절의 응답 코드. 도메인 셀들은
#: "패스가 어떻게 끝났는가"를 보고, 그것이 요청 안에서 났는지 워커에서 났는지는
#: 비동기 잡 셀(GroupApproveAsyncJobTest)이 따로 잠근다.
_JOB_ERROR_STATUS = {
    "revision_mismatch": 409,
    "not_found": 404,
    "judge_not_configured": 503,
    "storage_unavailable": 503,
    "internal_error": 500,
}


class _PassResponse:
    """접수(202) → 워커 1패스 → 조회를 동기 시절 응답 모양으로 접는다."""

    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


def _approval_path(project_id, group_id):
    return f"/projects/{project_id}/analysis/review-inbox/groups/{group_id}/approval"


def _run_worker(client):
    return asyncio.run(client._app.state.group_approval_runner.run_next())


def _approve(client, project_id, group_id, revision=0):
    response = client.post(
        f"/projects/{project_id}/analysis/review-inbox/groups/{group_id}/approve",
        json={"expected_revision": revision},
    )
    if response.status_code != 202:
        return response
    _run_worker(client)
    state = client.get(_approval_path(project_id, group_id))
    assert state.status_code == 200, state.text
    payload = state.json()
    assert payload["status"] == "done", payload
    if payload["error"] is not None:
        return _PassResponse(
            _JOB_ERROR_STATUS[payload["error"]],
            {"detail": payload["error_detail"]},
        )
    return _PassResponse(200, payload)


def _step_by(payload, candidate_id):
    return next(s for s in payload["steps"] if s["candidate_id"] == candidate_id)


def _statuses(client, project_id):
    items = client.get(
        f"/projects/{project_id}/analysis/review-inbox"
    ).json()["items"]
    return {item["candidate_id"]: item["status"] for item in items}


def _activity(client, project_id):
    response = client.get(f"/projects/{project_id}/activity")
    assert response.status_code == 200, response.text
    return response.json()["events"]


def _memories(w):
    return w["memory"].list_memories(project_id=w["project_id"])


class GroupNameCorrectionTest(unittest.TestCase):
    def test_corrects_only_names_before_group_approval(self):
        """Old path: approving every edit would mint multiple canonical memories.
        Over-correction: each member keeps its own observation and provenance.
        """
        w = _build(_ScriptedJudge(_no_change()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b",
                            payload={"name": "Aria", "observation": "watchful"})
        group = _open_group(w["groups"], w["project_id"], a, b)
        w["groups"].record_relation(
            w["project_id"], CHARACTER, a.id, b.id,
            verdict=IdentityRelationVerdict.SAME,
            rationale="같은 인물로 판정", source="judge", group_id=group.group_id,
        )
        path = f"/projects/{w['project_id']}/analysis/review-inbox/groups/{group.group_id}/correct-name"
        response = w["client"].post(path, json={"expected_revision": 0, "name": "Mina"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["group_revision"], 1)
        self.assertEqual(len(_memories(w)), 0)
        items = w["client"].get(f"/projects/{w['project_id']}/analysis/review-inbox").json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual({item["payload"]["name"] for item in items}, {"Mina"})
        self.assertEqual({item["payload"]["observation"] for item in items}, {"brave", "watchful"})
        self.assertEqual({item["identity_group"]["group_id"] for item in items}, {group.group_id})
        self.assertEqual({item["identity_group"]["group_revision"] for item in items}, {1})
        self.assertEqual({item["identity_group"]["identity_rationale_summary"] for item in items}, {"같은 인물로 판정"})
        self.assertEqual({item["status"] for item in items}, {"needs_review"})
        new_ids = {item["candidate_id"] for item in items}
        for item in items:
            source = w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=item["candidate_id"]
            )
            original = a if source.supersedes_candidate_id == a.id else b
            self.assertEqual(source.source_ref_ids, original.source_ref_ids)
            self.assertEqual(source.provenance, original.provenance)
            self.assertEqual(source.confidence, original.confidence)
        events = {(entry.event, entry.source.mongo_id)
                  for entry in w["index_repo"].outbox_entries.values()}
        self.assertTrue({(IndexSyncEvent.CANDIDATE_REMOVED, cid) for cid in (a.id, b.id)} <= events)
        self.assertTrue({(IndexSyncEvent.CANDIDATE_UPSERTED, cid) for cid in new_ids} <= events)
        self.assertEqual(len([row for row in _activity(w["client"], w["project_id"])
                              if row["action"] == "identity_group_name_corrected"]), 1)
        self.assertEqual({w["analysis"].get_candidate(project_id=w["project_id"], candidate_id=c.id).status.value for c in (a, b)}, {"superseded"})
        self.assertEqual(w["client"].post(path, json={"expected_revision": 0, "name": "Mina"}).status_code, 409)
        approved = _approve(w["client"], w["project_id"], group.group_id, revision=1)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(_memories(w)[0].payload["name"], "Mina")

    def test_retry_recovers_a_successor_left_outside_the_group(self):
        """An interrupted member append must not strand a pending candidate.
        A normal second correction still changes the name again at the next revision.
        """
        w = _build()
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        path = f"/projects/{w['project_id']}/analysis/review-inbox/groups/{group.group_id}/correct-name"
        original_add = w["groups"].add_member
        failed = False

        def fail_once(*args, **kwargs):
            nonlocal failed
            if not failed and kwargs["candidate_id"] not in (a.id, b.id):
                failed = True
                raise PyMongoError("member store unavailable")
            return original_add(*args, **kwargs)

        w["groups"].add_member = fail_once
        first = w["client"].post(path, json={"expected_revision": 0, "name": "Mina"})
        self.assertEqual(first.status_code, 503)
        w["groups"].add_member = original_add
        retry = w["client"].post(path, json={"expected_revision": 0, "name": "Mina"})
        self.assertEqual(retry.status_code, 200, retry.text)
        items = w["client"].get(f"/projects/{w['project_id']}/analysis/review-inbox").json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual({item["payload"]["name"] for item in items}, {"Mina"})
        second = w["client"].post(path, json={"expected_revision": 1, "name": "Mira"})
        self.assertEqual(second.status_code, 200, second.text)
        items = w["client"].get(f"/projects/{w['project_id']}/analysis/review-inbox").json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual({item["payload"]["name"] for item in items}, {"Mira"})

    def test_rejects_non_character_and_blank_name_without_changing_members(self):
        w = _build()
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        path = f"/projects/{w['project_id']}/analysis/review-inbox/groups/{group.group_id}/correct-name"
        self.assertEqual(w["client"].post(path, json={"expected_revision": 0, "name": "  "}).status_code, 400)
        self.assertEqual(w["groups"].get_group(w["project_id"], group.group_id).revision, 0)
        self.assertEqual(len(w["groups"].list_members(w["project_id"], group.group_id)), 2)
        event_group = w["groups"].create_group(
            w["project_id"], AnalysisCandidateType.EVENT_OBSERVATION
        )
        event_path = f"/projects/{w['project_id']}/analysis/review-inbox/groups/{event_group.group_id}/correct-name"
        self.assertEqual(w["client"].post(event_path, json={"expected_revision": 0, "name": "Mina"}).status_code, 400)


class AnsweredThreadApprovalTest(unittest.TestCase):
    """SoT v1.9.6 — 회수된 떡밥 그룹을 승인하면 답이 정본에 남는다.

    추출 프롬프트 v10 이 답을 가진 떡밥 후보를 원래 떡밥과 한 그룹으로 잇는다.
    - under-strict: 규칙이 없으면 judge 가 add_evidence/no_change 를 낼 때 답이
      정본에 안 올라가고(1), 답 없는 멤버의 update 가 답을 지운다(2).
    - over-strict: 인물 그룹이나 답 없는 떡밥끼리는 judge 판정을 그대로 따른다(3·4).
    """

    def _thread(self, judge, first, second):
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"],
                            logical_key="a", payload=first, candidate_type=QUESTION)
        b = _seed_candidate(w["analysis"], project_id=w["project_id"],
                            logical_key="b", payload=second, candidate_type=QUESTION)
        group = _open_group(w["groups"], w["project_id"], a, b, candidate_type=QUESTION)
        response = _approve(w["client"], w["project_id"], group.group_id)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        canonical = w["memory"].get_memory(
            project_id=w["project_id"], memory_id=payload["canonical_memory_id"])
        return payload, canonical, b

    def test_an_answer_reaches_the_canonical_without_a_judge_call(self):
        judge = _ScriptedJudge(_add_evidence())
        payload, canonical, b = self._thread(
            judge, {"question": "게이트의 정체는?"},
            {"question": "게이트의 정체는?", "answer": "실험장"})
        self.assertEqual(_step_by(payload, b.id)["action"], "update")
        self.assertEqual(canonical.payload["answer"], "실험장")
        self.assertEqual(judge.calls, [])

    def test_an_unanswered_update_never_erases_the_answer(self):
        payload, canonical, b = self._thread(
            _ScriptedJudge(_update()),
            {"question": "게이트의 정체는?", "answer": "실험장"},
            {"question": "게이트는 무엇인가?"})
        self.assertEqual(_step_by(payload, b.id)["action"], "add_evidence")
        self.assertEqual(canonical.payload["answer"], "실험장")

    def test_unanswered_questions_follow_the_judge(self):
        judge = _ScriptedJudge(_update())
        payload, canonical, b = self._thread(
            judge, {"question": "게이트의 정체는?"}, {"question": "게이트는 무엇인가?"})
        self.assertEqual(_step_by(payload, b.id)["action"], "update")
        self.assertEqual(canonical.payload["question"], "게이트는 무엇인가?")
        self.assertEqual(len(judge.calls), 1)

    def test_a_conflict_on_an_answered_canonical_stays_a_conflict(self):
        payload, _canonical, b = self._thread(
            _ScriptedJudge(_conflict()),
            {"question": "게이트의 정체는?", "answer": "실험장"},
            {"question": "다른 질문인가?"})
        self.assertEqual(_step_by(payload, b.id)["action"], "conflict")


class GroupApproveOrchestrationTest(unittest.TestCase):
    def test_first_eligible_member_becomes_the_canonical_seed(self):
        """승격 = 개별 confirm 경로 그대로 — 나머지는 그 canonical로 수렴한다."""
        w = _build(_ScriptedJudge(_no_change()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        canonical = payload["canonical_memory_id"]
        self.assertIsNotNone(canonical)
        seed = _step_by(payload, a.id)
        self.assertEqual(seed["status"], "applied")
        self.assertEqual(seed["action"], "create")
        self.assertEqual(seed["memory_id"], canonical)
        self.assertEqual(seed["version"], 1)
        # seed(a)의 canonical이 실제로 mint됐고 그 멤버는 confirmed다.
        seed_memory = w["memory"].get_memory(
            project_id=w["project_id"], memory_id=canonical)
        self.assertEqual(seed_memory.source_candidate_id, a.id)
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=a.id
            ).status.value, "confirmed"
        )
        self.assertFalse(payload["idempotent_replay"])

    def test_an_update_member_replaces_the_canonical_payload(self):
        w = _build(_ScriptedJudge(_update()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="b",
            payload={"name": "Ariel", "observation": "braver"},
        )
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        b_step = _step_by(payload, b.id)
        self.assertEqual(b_step["status"], "applied")
        self.assertEqual(b_step["action"], "update")
        self.assertEqual(b_step["version"], 2)
        # 버전 upsert — 새 canonical이 seed의 v1을 supersede하고 payload는 b의 것.
        new_canonical = w["memory"].get_memory(
            project_id=w["project_id"], memory_id=b_step["memory_id"])
        self.assertEqual(new_canonical.payload["observation"], "braver")
        self.assertEqual(
            new_canonical.supersedes, _step_by(payload, a.id)["memory_id"]
        )
        # 응답의 canonical 포인터는 버전 적용 뒤의 최신(v2)이다.
        self.assertEqual(payload["canonical_memory_id"], b_step["memory_id"])
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=b.id
            ).status.value, "confirmed"
        )
        # D2=A: conflict 없는 승인은 검토함을 비운다.
        self.assertEqual(_statuses(w["client"], w["project_id"]), {})

    def test_an_add_evidence_member_preserves_payload_and_unions_sources(self):
        w = _build(_ScriptedJudge(_add_evidence()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        b_step = _step_by(response.json(), b.id)
        self.assertEqual(b_step["action"], "add_evidence")
        new_canonical = w["memory"].get_memory(
            project_id=w["project_id"], memory_id=b_step["memory_id"])
        self.assertEqual(new_canonical.payload["observation"], "brave")  # 보존
        self.assertIn("source-a", tuple(new_canonical.source_ref_ids))
        self.assertIn("source-b", tuple(new_canonical.source_ref_ids))  # 합집합
        self.assertEqual(new_canonical.version, 2)

    def test_a_no_change_member_is_confirmed_without_a_new_memory_write(self):
        w = _build(_ScriptedJudge(_no_change()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        b_step = _step_by(payload, b.id)
        self.assertEqual(b_step["status"], "applied")
        self.assertEqual(b_step["action"], "no_change")
        # memory write는 없다 — 프로젝트 memory는 seed의 v1 하나뿐.
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(b_step["memory_id"], payload["canonical_memory_id"])
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=b.id
            ).status.value, "confirmed"
        )

    def test_a_conflict_member_stays_needs_review_and_queues_review(self):
        w = _build(_ScriptedJudge(_conflict()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        b_step = _step_by(payload, b.id)
        self.assertEqual(b_step["status"], "conflict")
        self.assertEqual(b_step["action"], "conflict")
        self.assertEqual(b_step["memory_id"], payload["canonical_memory_id"])
        # 후보는 needs_review 잔류 + 검토 대기열에 OPEN 행(적용 경로와 같은 모양).
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=b.id
            ).status.value, "needs_review"
        )
        open_entries = w["queue"].list_open(w["project_id"])
        self.assertEqual([e.candidate_id for e in open_entries], [b.id])
        self.assertEqual(
            open_entries[0].matched_memory_id, payload["canonical_memory_id"]
        )

    def test_the_judge_target_is_always_the_group_canonical(self):
        """canonical 중복 생성 방지 — 대상은 scope matcher가 아니라 그룹 canonical이다.

        스파이 judge가 받은 memory가 seed canonical 그 하나여야 한다. judge가 그
        canonical을 받지 못하고 스스로 대상을 고른다면(예: create 폴스루) 이 셀과
        감사 상관 셀이 같이 물린다.
        """
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        canonical = response.json()["canonical_memory_id"]
        self.assertEqual(judge.calls, [(b.id, canonical)])
        # 프로젝트 memory는 seed canonical 하나뿐 — 두 번째 canonical이 없다.
        self.assertEqual(len(_memories(w)), 1)

    def test_an_individually_promoted_member_is_adopted_not_duplicated(self):
        """승격된 멤버가 있는 그룹은 그 memory를 canonical로 채택한다.

        잃어버린 approval 문서의 재구성 축이자(저장 실패 창) "개별 승격 뒤 그룹
        승인" 경로의 중복 방지다 — 채택이 없으면 seed가 두 번째 canonical을 mint한다.
        """
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        # b가 그룹 밖에서 개별 승격됐다(상태는 needs_review 유지).
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{b.id}/promote"
        ).status_code, 200)
        promoted = _memories(w)
        self.assertEqual(len(promoted), 1)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        # 채택: canonical은 b가 이미 가진 memory다(새 mint 아님).
        self.assertEqual(payload["canonical_memory_id"], promoted[0].id)
        # a는 그 canonical로 수렴하고, 두 번째 canonical은 생기지 않는다.
        self.assertEqual(judge.calls, [(a.id, promoted[0].id)])
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=b.id
            ).status.value, "confirmed"
        )

    def test_members_already_terminal_are_skipped(self):
        """terminal 멤버는 rejected·superseded로 시드한다 — confirm이 남기는
        canonical이 채택 규칙을 통해 나머지 멤버의 판정 대상을 바꾸는 간섭 없이
        skip 축만 잰다. superseded는 Slice 4 검증 B1의 교훈(무셀 방향)을 승인
        경로에도 적용한 것 — skip을 두 값 열거로 좁히는 과잉 교정이 이 셀에
        걸린다(그 좁힘 아래 superseded 멤버의 상태 검사가 전이 예외를 흘린다)."""
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        rejected = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="c")
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{rejected.id}/reject"
        ).status_code, 200)
        superseded = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="d")
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{superseded.id}/edit",
            json={"payload": {"name": "Ariel", "observation": "edited"}},
        ).status_code, 200)
        group = _open_group(w["groups"], w["project_id"], a, b, rejected, superseded)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        for terminal in (rejected, superseded):
            t_step = _step_by(payload, terminal.id)
            self.assertEqual(t_step["status"], "skipped")
            self.assertIsNone(t_step["action"])
            self.assertIsNone(t_step["memory_id"])
        # terminal 멤버는 판정 대상이 아니다.
        judged = {candidate_id for candidate_id, _ in judge.calls}
        self.assertNotIn(rejected.id, judged)
        self.assertNotIn(superseded.id, judged)

    def test_a_judge_failure_marks_the_step_failed_and_ends_the_pass(self):
        """D4=A — ProviderError는 그 step=failed·패스 종료, 응답은 200(부분 실패 가시)."""
        judge = _ScriptedJudge(_gateway_down())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        c = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="c")
        group = _open_group(w["groups"], w["project_id"], a, b, c)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(_step_by(payload, a.id)["status"], "applied")
        self.assertEqual(_step_by(payload, b.id)["status"], "failed")
        self.assertEqual(_step_by(payload, b.id)["error"], "ProviderError")
        self.assertEqual(_step_by(payload, c.id)["status"], "pending")
        # 실패 멤버의 상태·memory는 그대로다.
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=b.id
            ).status.value, "needs_review"
        )
        self.assertEqual(len(_memories(w)), 1)

    def test_a_retry_resumes_without_reexecuting_applied_steps(self):
        """중간 실패 뒤 재시도 — applied는 재실행하지 않고 failed/pending을 이어간다."""
        judge = _ScriptedJudge(_gateway_down())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        c = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="c")
        group = _open_group(w["groups"], w["project_id"], a, b, c)
        self.assertEqual(
            _approve(w["client"], w["project_id"], group.group_id).status_code, 200
        )

        # 게이트웨이가 회복됐다 — 같은 revision으로 재호출.
        judge.results = [_no_change(), _no_change()]
        retry = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(retry.status_code, 200, retry.text)
        payload = retry.json()
        self.assertEqual(_step_by(payload, a.id)["status"], "applied")
        self.assertEqual(_step_by(payload, b.id)["status"], "applied")
        self.assertEqual(_step_by(payload, c.id)["status"], "applied")
        # seed(a)는 재실행되지 않았다 — canonical도 a의 memory도 하나뿐.
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(payload["canonical_memory_id"], _memories(w)[0].id)
        self.assertFalse(payload["idempotent_replay"])

    def test_a_completed_approval_replay_is_a_full_noop(self):
        """같은 revision 재전송 — 저장된 step을 그대로 돌려주고 아무 것도 다시 하지 않는다."""
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        first = _approve(w["client"], w["project_id"], group.group_id)
        self.assertEqual(first.status_code, 200, first.text)

        replay = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["steps"], first.json()["steps"])
        self.assertTrue(replay.json()["idempotent_replay"])
        # judge 재호출 없음(판정 pair는 첫 패스의 1회뿐) · 활동 행도 늘지 않는다.
        self.assertEqual(len(judge.calls), 1)
        self.assertEqual(
            len([e for e in _activity(w["client"], w["project_id"])
                 if e["action"] == "identity_group_approved"]), 1
        )

    def test_a_revision_mismatch_is_409_with_the_current_revision_in_detail(self):
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        # 판정이 모순을 올렸다 — revision 0→1.
        w["groups"].set_group_status(
            w["project_id"], group.group_id, IdentityGroupStatus.CONTRADICTED
        )

        response = _approve(w["client"], w["project_id"], group.group_id, revision=0)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("group is at revision 1", response.json()["detail"])
        # 아무 것도 시작하지 않았다.
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=a.id
            ).status.value, "needs_review"
        )
        self.assertEqual(_memories(w), ())

    def test_judge_not_configured_fails_fast_with_503_and_nothing_started(self):
        """eligible≥2인데 judge가 없으면 compare endpoint 선례대로 503 — 반쪽 상태 금지."""
        w = _build()  # judge=None
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=a.id
            ).status.value, "needs_review"
        )
        self.assertEqual(_memories(w), ())

    def test_a_single_eligible_member_approves_without_a_judge(self):
        """eligible==1이면 판정이 필요 없다 — judge 미구성 503은 남은 멤버가 있을 때뿐.

        terminal 멤버를 rejected로 시드한다 — confirm은 승격을 동반해 canonical을
        남기고, 그러면 채택 규칙이 남은 eligible 멤버를 판정 대상으로 만들어
        judge가 필요해지기 때문이다(그 경우의 503은 셀 12가 잠근다).
        """
        w = _build()  # judge=None
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        rejected = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="c")
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{rejected.id}/reject"
        ).status_code, 200)
        group = _open_group(w["groups"], w["project_id"], a, rejected)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(_step_by(payload, a.id)["status"], "applied")
        self.assertEqual(_step_by(payload, rejected.id)["status"], "skipped")

    def test_the_adopted_canonicals_own_member_needs_no_judge(self):
        """★ 2026-09-06 독립 검증 B1 — 판정이 필요 없는 승인이 503으로 거부됐다.

        개별 승격된 멤버(`promote`)는 canonical 을 가진 채 needs_review 로 남는다.
        그 멤버가 **유일한 runnable** 이면 루프는 그를 seed 가지로 닫으므로
        (`canonical.source_candidate_id == candidate_id`) 판정 대상이 0인데,
        `to_judge` 는 canonical 이 있다는 이유로 면제를 잃어 503 을 냈다 —
        리터럴 ⑦("남은 멤버가 있을 때만 judge 가 필요하다")과 정면 충돌이고,
        judge 를 구성하지 않는 한 그 그룹은 영영 승인할 수 없었다.
        """
        w = _build()  # judge=None — 판정이 필요 없으면 없어도 통과해야 한다
        promoted_member = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="b")
        rejected = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="c")
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{rejected.id}/reject"
        ).status_code, 200)
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{promoted_member.id}/promote"
        ).status_code, 200)
        adopted = _memories(w)
        self.assertEqual(len(adopted), 1)
        group = _open_group(w["groups"], w["project_id"], promoted_member, rejected)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        # 채택된 canonical 그대로 — 두 번째 canonical 을 mint 하지 않는다.
        self.assertEqual(payload["canonical_memory_id"], adopted[0].id)
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(_step_by(payload, promoted_member.id)["status"], "applied")
        self.assertEqual(_step_by(payload, rejected.id)["status"], "skipped")

    def test_a_runnable_member_outside_the_adopted_canonical_needs_the_judge(self):
        """B1 수정의 **과잉 방향 짝**(검증자 H4) — 면제를 넓혀 정상 503 을 지우면 문다.

        ★ 설정이 까다롭다. 채택 원천 멤버가 **runnable 안에 있으면** 옛 식과 새 식이
        같은 값을 내서 변이를 못 잡는다(초안이 그렇게 썼다가 `exempt = 1` 변이를
        놓쳤다). 갈리는 자리는 **채택 원천이 terminal 이라 runnable 밖일 때**다 —
        `confirm` 은 승격을 동반해 canonical 을 남기고 그 멤버는 skipped 가 되므로,
        남은 멤버는 그 canonical 을 대상으로 **판정을 받아야 한다.** 면제를 무조건
        1 로 두거나 `canonical is not None` 을 통째로 면제로 바꾸면 이 승인이 판정
        없이 200 으로 닫혀 반쪽 상태가 된다.

        기존 셀 11 의 docstring 이 이 경우를 *"셀 12가 잠근다"* 고 적었지만 셀 12 는
        canonical 이 **없는** 형태라 실제로는 무셀이었다.
        """
        w = _build()  # judge=None
        confirmed = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="a")
        remaining = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="b")
        # confirm 은 승격을 동반한다 — canonical 이 남고 멤버 자신은 terminal 이다.
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{confirmed.id}/confirm"
        ).status_code, 200)
        adopted = _memories(w)
        self.assertEqual(len(adopted), 1)
        group = _open_group(w["groups"], w["project_id"], confirmed, remaining)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 503, response.text)
        # ★ 상태코드만으로는 부족하다 — 판정 단계의 `judge_against` 도 같은 503 을
        # 낸다. 이 fail-fast 가 사는 이유는 **시작 전**이라는 것이고, 그 차이는
        # 진행 문서에서만 보인다. 면제를 넓히면 패스가 진행돼 문서가 남는다.
        self.assertIsNone(
            w["approvals"].get(w["project_id"], group.group_id),
            "판정이 필요한데 judge 가 없으면 아무것도 시작하지 않는다 — "
            "진행 문서가 남으면 반쪽 상태다",
        )
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=remaining.id
            ).status.value, "needs_review"
        )
        self.assertEqual(len(_memories(w)), 1)

    def test_approval_leaves_the_group_and_member_rows_untouched(self):
        """★ 2026-09-06 독립 검증 B2 — D3=A "그룹·멤버·relation 행 불변"의 멤버행 축.

        행동은 계약대로였지만 **관측면이 진행 문서(steps) 기반**이라 멤버행을 지워도
        승인 응답·replay 가 똑같았다(검증자 실측: 삭제 후 replay 200·steps 동일).
        Slice 4 의 우연 잠금(거절 응답이 live 멤버를 순회한다)은 승인 구조에서
        성립하지 않는다 — 그래서 행을 **직접** 단정한다.
        """
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        before = w["groups"].get_group(w["project_id"], group.group_id)

        response = _approve(w["client"], w["project_id"], group.group_id)
        self.assertEqual(response.status_code, 200, response.text)

        after = w["groups"].get_group(w["project_id"], group.group_id)
        self.assertEqual(after.status, before.status)
        self.assertEqual(after.revision, before.revision)
        members = w["groups"].list_members(w["project_id"], group.group_id)
        self.assertEqual(
            {member.candidate_id for member in members}, {a.id, b.id},
            "승인은 멤버행을 지우거나 더하지 않는다(D3=A)",
        )

    def test_steps_are_sorted_by_candidate_id_not_by_membership_order(self):
        """H2(2026-09-06 독립 검증) — 리터럴 ⑨ "steps 는 후보 id 정렬"이 무셀이었다.

        모든 기존 셀에서 added_at 순 == id 순이라 **정렬을 지워도 관측이 같았다**
        (Slice 4 M8 과 같은 형태의 우연 통과).

        ★ 어긋남을 만들려면 클록을 직접 전진시켜야 한다. `_FixedClock` 은 자동으로
        가지 않으므로 `_open_group` 처럼 한 번에 넣으면 **멤버 added_at 이 전부
        같고**, 그러면 `list_members` 가 동률을 candidate_id 로 깨서 결과가 이미
        id 순이 된다 — 초안 셀이 그 함정에 빠져 정렬 제거 변이를 놓쳤다.
        여기서는 **id 가 큰 멤버를 먼저·이른 시각에** 넣어 두 순서를 반대로 만든다.
        """
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        first = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="a")
        second = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="b")
        earlier_added, later_added = sorted(
            (first, second), key=lambda c: c.id, reverse=True
        )
        self.assertGreater(earlier_added.id, later_added.id)
        group = w["groups"].create_group(w["project_id"], CHARACTER)
        for candidate in (earlier_added, later_added):
            w["groups"].add_member(
                project_id=w["project_id"], group_id=group.group_id,
                candidate_id=candidate.id, candidate_type=CHARACTER,
            )
            w["clock"].advance()  # added_at 을 실제로 갈라 놓는다
        listed = [
            member.candidate_id
            for member in w["groups"].list_members(w["project_id"], group.group_id)
        ]
        self.assertEqual(
            listed, [earlier_added.id, later_added.id],
            "가입 순서가 id 순서와 반대여야 이 셀이 의미를 갖는다",
        )

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        ordering = [step["candidate_id"] for step in response.json()["steps"]]
        self.assertEqual(
            ordering, [later_added.id, earlier_added.id],
            "steps 는 가입 순이 아니라 후보 id 순이다(리터럴 ⑨)",
        )
        self.assertEqual(ordering, sorted(ordering))

    def test_a_group_with_no_eligible_members_is_a_noop_replay(self):
        w = _build(_ScriptedJudge(_no_change()))
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        for candidate in (a, b):
            self.assertEqual(w["client"].post(
                f"/projects/{w['project_id']}/analysis/candidates/{candidate.id}/confirm"
            ).status_code, 200)
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload["idempotent_replay"])
        # 두 멤버 모두 개별 confirm으로 끝났다 — 채택은 가장 이른 멤버의 canonical을
        # 읽기면에 드러낼 뿐, 이 호출의 변경으로 세지 않는다(replay·행 없음).
        self.assertEqual(payload["canonical_memory_id"], _memories(w)[0].id)
        self.assertEqual(
            [s["status"] for s in payload["steps"]], ["skipped", "skipped"]
        )
        self.assertEqual(
            [e for e in _activity(w["client"], w["project_id"])
             if e["action"] == "identity_group_approved"], []
        )

    def test_a_contradicted_group_can_still_be_approved(self):
        """contradicted도 묶는다(읽기면·거절과 같은 순서) — 승인이 모순을 해소한다."""
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        w["groups"].set_group_status(
            w["project_id"], group.group_id, IdentityGroupStatus.CONTRADICTED
        )

        response = _approve(w["client"], w["project_id"], group.group_id, revision=1)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [s["status"] for s in response.json()["steps"]],
            ["applied", "applied"],
        )

    def test_closed_group_is_404(self):
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        group = _open_group(w["groups"], w["project_id"], a)
        w["groups"].set_group_status(
            w["project_id"], group.group_id, IdentityGroupStatus.CLOSED
        )

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 404)

    def test_unknown_group_is_404(self):
        w = _build(_ScriptedJudge(_no_change()))

        response = _approve(w["client"], w["project_id"], "cig:does-not-exist")

        self.assertEqual(response.status_code, 404)

    def test_another_projects_group_is_404_for_this_project(self):
        w = _build(_ScriptedJudge(_no_change()))
        other_id = w["client"].post("/projects", json={"name": "Other"}).json()["id"]
        foreign = _seed_candidate(
            w["analysis"], project_id=other_id, logical_key="x")
        foreign_group = _open_group(w["groups"], other_id, foreign)

        response = _approve(w["client"], w["project_id"], foreign_group.group_id)

        self.assertEqual(response.status_code, 404)

    def test_missing_project_is_404(self):
        w = _build(_ScriptedJudge(_no_change()))

        response = _approve(w["client"], "does-not-exist", "cig:any")

        self.assertEqual(response.status_code, 404)

    def test_an_applied_member_leaves_the_index_and_resolves_its_queue(self):
        """D2=A — confirm과 같은 부수효과: de-index enqueue + 열린 conflict resolve."""
        judge = _ScriptedJudge(_update())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        # b에 열린 conflict 대기열 행이 있었다 — 승인(applied)은 그것을 RESOLVED로.
        w["queue"].enqueue(
            project_id=w["project_id"], job_id=b.job_id, candidate_id=b.id,
            candidate_type=CHARACTER,
            action=CompareAction.CONFLICT, matched_memory_id="mem:old",
            rationale="prior conflict",
        )
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(w["queue"].list_open(w["project_id"]), ())
        removed = [
            entry for entry in w["index_repo"].outbox_entries.values()
            if entry.event is IndexSyncEvent.CANDIDATE_REMOVED
        ]
        # 두 멤버 모두 needs_review를 떠났다 — 개별 confirm과 같은 de-index 면.
        self.assertEqual(
            sorted(entry.source.mongo_id for entry in removed),
            sorted([a.id, b.id]),
        )


class GroupApproveActivityLogTest(unittest.TestCase):
    def test_approval_records_one_group_level_activity_row(self):
        """Slice 4 A안에 묶인 모양 — 그룹 행 1줄, after에 세 수, 멤버별 행 없음."""
        judge = _ScriptedJudge(_conflict())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        confirmed = _seed_candidate(
            w["analysis"], project_id=w["project_id"], logical_key="c")
        self.assertEqual(w["client"].post(
            f"/projects/{w['project_id']}/analysis/candidates/{confirmed.id}/confirm"
        ).status_code, 200)
        group = _open_group(w["groups"], w["project_id"], a, b, confirmed)
        _approve(w["client"], w["project_id"], group.group_id)

        events = _activity(w["client"], w["project_id"])
        rows = [e for e in events if e["action"] == "identity_group_approved"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target_type"], "candidate_identity_group")
        self.assertEqual(rows[0]["target_id"], group.group_id)
        self.assertEqual(rows[0]["after"], "applied=1, conflict=1, skipped=1")
        # 멤버별 candidate_confirmed 행은 남기지 않는다 — 같은 사실의 두 번째
        # 정본. (셋업의 개별 confirm 행은 대상이 confirmed 멤버 하나뿐이다.)
        self.assertEqual(
            [e for e in events
             if e["action"] == "candidate_confirmed"
             and e["target_id"] in (a.id, b.id)],
            [],
        )

    def test_a_noop_approval_records_no_activity_row(self):
        judge = _ScriptedJudge(_no_change())
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        _approve(w["client"], w["project_id"], group.group_id)
        before = _activity(w["client"], w["project_id"])

        _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(_activity(w["client"], w["project_id"]), before)


class GroupApproveStorageFailureTest(unittest.TestCase):
    """Slice 4 검증 H1 이관 — mid-loop 스토리지 실패→503, 재호출이 이어간다."""

    def test_storage_failure_midway_answers_503_and_the_retry_resumes(self):
        judge = _ScriptedJudge(_no_change())
        flaky = _FlakyApprovalRepository(
            InMemoryCandidateIdentityGroupApprovalRepository(), fail_on=2
        )
        w = _build(judge, approval_repository=flaky)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        failed = _approve(w["client"], w["project_id"], group.group_id)

        # 503(전역 저장소 handler) — seed의 confirm/promote는 이미 durable하다.
        self.assertEqual(failed.status_code, 503, failed.text)
        self.assertEqual(
            w["analysis"].get_candidate(
                project_id=w["project_id"], candidate_id=a.id
            ).status.value, "confirmed"
        )
        self.assertEqual(len(_memories(w)), 1)
        # approval 문서는 첫 저장(멤버십 동기)에서만 성공 — canonical 기록 전에 죽었다.
        stored = w["approvals"].get(w["project_id"], group.group_id)
        self.assertIsNotNone(stored)
        self.assertIsNone(stored.canonical_memory_id)

        # 같은 revision 재호출 — seed의 canonical을 채택해 이어간다(재mint 금지).
        retry = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(retry.status_code, 200, retry.text)
        payload = retry.json()
        self.assertEqual(
            [s["status"] for s in payload["steps"]], ["applied", "applied"]
        )
        self.assertEqual(_step_by(payload, a.id)["action"], "create")
        # canonical은 a의 것 하나 — 503 창이 두 번째 canonical을 만들지 않았다.
        self.assertEqual(len(_memories(w)), 1)
        self.assertEqual(payload["canonical_memory_id"], _memories(w)[0].id)


class GroupApproveAuditRowsTest(unittest.TestCase):
    """실 adapter + seam C — 판정 pair당 1행·site·correlation_id=group_id·재분류.

    Slice 5는 compare judge adapter를 재사용한다(신규 site 아님 — 브리프
    "계획·선례가 이미 묶은 것"). approve endpoint가 llm_call_scope를 열어
    correlation_id=group_id로 묶는 모양을 실측한다.
    """

    def _audit(self):
        return LlmCallAuditService(InMemoryLlmCallAuditRepository())

    def _compare_judge(self, *contents):
        templates = PromptTemplateService(InMemoryPromptTemplateRepository())
        seed_analysis_compare_template(templates)
        return TerminalJsonCompareJudge(
            _observed(LlmCallSite.COMPARE_JUDGE, *contents),
            prompt_templates=templates,
        )

    @staticmethod
    def _content(action):
        return json.dumps({"action": action, "rationale": "r"}, ensure_ascii=False)

    def test_each_judged_member_leaves_exactly_one_row_under_the_group(self):
        audit = self._audit()
        judge = self._compare_judge(self._content("no_change"))
        w = _build(judge, audit=audit)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual(response.status_code, 200, response.text)
        calls = audit.list_calls(w["project_id"])
        judged = [c for c in calls if c.call_site == "compare_judge"]
        # 판정 pair당 1행 — seed는 judge를 거치지 않으므로 1행뿐.
        self.assertEqual(len(judged), 1)
        self.assertEqual(judged[0].correlation_id, group.group_id)

    def test_a_terminal_parse_rejection_is_reclassified_and_fails_the_step(self):
        audit = self._audit()
        judge = self._compare_judge("not json", "still not json")
        w = _build(judge, audit=audit)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)

        response = _approve(w["client"], w["project_id"], group.group_id)

        # D4=A: parse 거부도 step=failed·200(상태 가시) — 마지막 행은 parse_error.
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(_step_by(payload, b.id)["status"], "failed")
        self.assertEqual(_step_by(payload, b.id)["error"], "InvalidJudgeResult")
        calls = [
            c for c in audit.list_calls(w["project_id"])
            if c.call_site == "compare_judge"
        ]
        self.assertEqual(len(calls), 2)  # 시도 + repair
        # list_calls 는 최신 우선 — 재분류된 행은 맨 앞이다.
        self.assertEqual(calls[0].outcome, "parse_error")


class GroupApproveAsyncJobTest(unittest.TestCase):
    """그룹 승인 비동기 잡(2026-12-04 브리프 D1~D4=A).

    동기 패스가 LLM 지연으로 프록시 100초 상한을 넘겨 524 를 냈다. 요청은 202
    접수만 하고 패스는 워커가 돈다.

    양방향 회귀:
    - under-strict: POST 가 패스를 요청 안에서 돌리거나(판정·정본 쓰기가 접수
      응답 전에 일어남), 활성 잡을 두 번 접수하거나, 워커가 낡은 revision 으로
      패스를 돌리면 재실패.
    - over-strict: 접수 전 거부(409)를 잡으로 미루거나, 끝난 잡의 재접수를 막거나,
      provider 를 안 부른 패스까지 과금하면 재실패.
    """

    def _two_member_group(self, judge):
        w = _build(judge)
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        group = _open_group(w["groups"], w["project_id"], a, b)
        return w, group

    def _post(self, w, group, revision=0):
        return w["client"].post(
            f"/projects/{w['project_id']}/analysis/review-inbox/groups/"
            f"{group.group_id}/approve",
            json={"expected_revision": revision},
        )

    def _state(self, w, group):
        response = w["client"].get(_approval_path(w["project_id"], group.group_id))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_post_only_enqueues_and_the_worker_runs_the_pass(self):
        judge = _ScriptedJudge(_no_change())
        w, group = self._two_member_group(judge)

        response = self._post(w, group)

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["status"], "queued")
        # 접수만 했다 — 판정도 정본 쓰기도 아직 없다.
        self.assertEqual(judge.calls, [])
        self.assertEqual(list(_memories(w)), [])
        self.assertEqual(self._state(w, group)["status"], "queued")

        _run_worker(w["client"])

        state = self._state(w, group)
        self.assertEqual(state["status"], "done")
        self.assertIsNone(state["error"])
        self.assertEqual(
            {step["status"] for step in state["steps"]}, {"applied"}
        )
        self.assertFalse(state["idempotent_replay"])
        self.assertEqual(len(judge.calls), 1)

    def test_a_group_never_approved_reads_as_status_null(self):
        w, group = self._two_member_group(_ScriptedJudge())
        state = self._state(w, group)
        self.assertIsNone(state["status"])
        self.assertEqual(state["steps"], [])

    def test_a_running_job_is_visible_to_the_poll(self):
        w, group = self._two_member_group(_ScriptedJudge())
        self._post(w, group)
        w["approvals"].claim_next_job(claim_timeout_seconds=900)
        self.assertEqual(self._state(w, group)["status"], "running")

    def test_resubmitting_an_active_job_does_not_queue_a_second_pass(self):
        judge = _ScriptedJudge(_no_change())
        w, group = self._two_member_group(judge)
        first = self._post(w, group).json()
        second = self._post(w, group)

        self.assertEqual(second.status_code, 202, second.text)
        self.assertEqual(second.json()["queued_at"], first["queued_at"])
        self.assertIsNotNone(_run_worker(w["client"]))
        self.assertIsNone(_run_worker(w["client"]))
        self.assertEqual(len(judge.calls), 1)

    def test_a_finished_job_can_be_resubmitted_to_resume_a_failed_member(self):
        judge = _ScriptedJudge(_gateway_down(), _no_change())
        w, group = self._two_member_group(judge)

        failed = _approve(w["client"], w["project_id"], group.group_id)
        self.assertIn("failed", {s["status"] for s in failed.json()["steps"]})
        resumed = _approve(w["client"], w["project_id"], group.group_id)

        self.assertEqual({s["status"] for s in resumed.json()["steps"]}, {"applied"})
        self.assertEqual(len(judge.calls), 2)

    def test_a_revision_mismatch_is_still_refused_before_enqueue(self):
        w, group = self._two_member_group(_ScriptedJudge())
        response = self._post(w, group, revision=7)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIsNone(self._state(w, group)["status"])

    def test_a_revision_bump_while_queued_ends_the_job_without_a_pass(self):
        judge = _ScriptedJudge(_no_change())
        w, group = self._two_member_group(judge)
        self._post(w, group)
        w["groups"].bump_revision(w["project_id"], group.group_id)

        _run_worker(w["client"])

        state = self._state(w, group)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["error"], "revision_mismatch")
        self.assertEqual(judge.calls, [])
        self.assertEqual(list(_memories(w)), [])

    def test_the_worker_charges_once_only_when_it_called_the_provider(self):
        audit = LlmCallAuditService(InMemoryLlmCallAuditRepository())
        judge = GroupApproveAuditRowsTest()._compare_judge(
            GroupApproveAuditRowsTest._content("no_change")
        )
        w = _build(judge, audit=audit)
        charged = []
        runner = w["client"]._app.state.group_approval_runner
        runner._charge = charged.append
        a = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="a")
        b = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="b")
        solo = _seed_candidate(w["analysis"], project_id=w["project_id"], logical_key="c")
        judged_group = _open_group(w["groups"], w["project_id"], a, b)
        seed_only_group = _open_group(w["groups"], w["project_id"], solo)

        _approve(w["client"], w["project_id"], judged_group.group_id)
        _approve(w["client"], w["project_id"], seed_only_group.group_id)

        # 판정을 부른 패스만 1회 — seed 승격뿐인 패스는 provider 를 안 불렀다.
        self.assertEqual([job.group_id for job in charged], [judged_group.group_id])


class CandidateIdentityGroupApprovalStoreTest(unittest.TestCase):
    """승인 진행 상태 저장(Slice 5 신규 저장 단위) — Slice 0 저장 계약과 같은 축."""

    def _service(self):
        return CandidateIdentityGroupApprovalService(
            InMemoryCandidateIdentityGroupApprovalRepository()
        )

    def test_save_and_get_round_trip_with_project_isolation(self):
        service = self._service()
        approval = CandidateIdentityGroupApproval(
            group_id="cig:a", project_id="p1", expected_revision=0,
            canonical_memory_id="mem:1",
            steps=(
                GroupApprovalStep(
                    candidate_id="cand:a",
                    status=GroupApprovalStepStatus.APPLIED,
                    action="create", memory_id="mem:1", version=1, error=None,
                ),
            ),
            created_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
            updated_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
        )

        stored = service.save(approval)

        self.assertEqual(service.get("p1", "cig:a"), stored)
        self.assertEqual(stored.steps, approval.steps)  # 본체는 호출자 값 그대로
        self.assertIsNone(service.get("p2", "cig:a"))
        self.assertIsNone(service.get("p1", "cig:other"))

    def test_purge_project_removes_only_that_project(self):
        service = self._service()

        def _approval(group_id, project_id):
            return CandidateIdentityGroupApproval(
                group_id=group_id, project_id=project_id, expected_revision=0,
                canonical_memory_id=None, steps=(),
                created_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
                updated_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
            )

        service.save(_approval("cig:a", "p1"))
        kept = service.save(_approval("cig:b", "p2"))

        service.purge_project("p1")

        self.assertIsNone(service.get("p1", "cig:a"))
        self.assertEqual(service.get("p2", "cig:b"), kept)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
