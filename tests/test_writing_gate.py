"""Phase 5.2 Writing Gate regressions (owner D1=A/D2=B/D3=A/D4=A)."""

import asyncio
import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from services.application.app.analysis.models import AnalysisCandidateType, AnalysisProvenance
from services.application.app.analysis.prompt_templates import (
    InMemoryPromptTemplateRepository, PromptTemplateService,
)
from services.application.app.context_search.models import (
    ContextBudget, ContextPackage, ContextSearchErrorType, ContextSearchPurpose,
)
from services.application.app.context_search.service import (
    ContextSearchBudgetExceeded, ContextSearchFailed, canonical_memory_item,
)
from services.application.app.core_sot.service import CoreSotService, InMemoryCoreSotRepository
from services.application.app.main import create_app
from services.application.app.memory.models import MemoryEntry, MemoryStatus, PromotionMode
from services.application.app.memory.service import InMemoryMemoryRepository, MemoryService
from services.application.app.writing.gate import (
    InvalidWritingGateResult, WritingGateError, WritingGateService,
    parse_writing_gate_result,
    seed_writing_gate_template,
)
from services.application.app.writing.models import (
    WritingCandidate, WritingGateDecision, WritingGateFindingType,
    WritingOutputType, WritingRequest, WritingTaskType,
)
from services.application.app.writing.metering import MeteredCallError
from services.application.app.observability.llm_call_audit import (
    InMemoryLlmCallAuditRepository, LlmCallAuditService, LlmCallOutcome,
    LlmCallSite,
)
from services.application.app.observability.llm_call_scope import ObservedProvider
from services.llm_gateway.app.errors import ProviderError, ProviderErrorCode
from services.llm_gateway.app.provider import GenerationResult, TokenUsage
from tests.auth_support import authenticate

try:  # pymongo is optional for the in-memory path
    from pymongo.errors import AutoReconnect as _STORAGE_FAILURE
except ModuleNotFoundError:  # pragma: no cover - the driver is present in CI
    _STORAGE_FAILURE = None


def _package(project_id="p1", *, constraints=(), do_not_use=()):
    return ContextPackage(project_id=project_id,
        purpose=ContextSearchPurpose.WRITING_CONTEXT,
        macro_items=(), micro_evidence=(),
        constraints=tuple(constraints), do_not_use=tuple(do_not_use),
        token_estimate_total=0, degraded=False)


def _request(project_id="p1"):
    return WritingRequest(request_id="wr1", project_id=project_id,
        task_type=WritingTaskType.CONTINUE_SCENE, instruction="이어서 써줘")


def _candidate(project_id="p1", text="아린은 문을 열었다."):
    return WritingCandidate(request_id="wr1", project_id=project_id,
        task_type=WritingTaskType.CONTINUE_SCENE,
        output_type=WritingOutputType.DRAFT_PATCH, text=text)


def _output(findings=None):
    # Schema audit A: the gate output contract has no top-level decision —
    # the server derives it from the findings. A legacy fixture still carrying
    # a "decision" key is the rejected-by-schema case (see GateContractTest).
    return json.dumps({"findings": findings or [],
                       "checked_constraints": ["POV 제한 시점"]},
                      ensure_ascii=False)


def _finding(*, recommendation="revise", finding_type="continuity",
             severity="error"):
    return {"type": finding_type, "severity": severity,
            "message": "앞 문단과 상태가 다르다.", "evidence": "문을 열었다",
            "recommended_decision": recommendation}


class _Provider:
    def __init__(self, content=None, error=None):
        self.content = content if content is not None else _output()
        self.error = error
        self.calls = 0
        self.last_request = None

    async def generate(self, request):
        self.calls += 1
        self.last_request = request
        if self.error:
            raise self.error
        return GenerationResult(model="fake-gate", content=self.content,
            finish_reason="stop", usage=TokenUsage(1, 1))


def _service(provider, **kwargs):
    templates = PromptTemplateService(InMemoryPromptTemplateRepository())
    seed_writing_gate_template(templates)
    return WritingGateService(provider, prompt_templates=templates, **kwargs)


class GateCharacterMemoryTest(unittest.TestCase):
    @staticmethod
    def memory(memory_id, name, observation, **payload):
        return MemoryEntry(
            id=memory_id, project_id="p1", memory_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            status=MemoryStatus.CANONICAL, provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=1.0, source_ref_ids=(),
            payload={"name": name, "observation": observation, **payload},
            version=1, analysis_job_id="job", source_candidate_id=memory_id,
            promotion_mode=PromotionMode.MANUAL, applied_threshold=None,
        )

    @staticmethod
    def render(candidate, package, *records):
        repository = InMemoryMemoryRepository()
        for record in records:
            repository.put_memory(record)
        provider = _Provider()
        gate = _service(provider, memory=MemoryService(repository))
        asyncio.run(gate.evaluate(request=_request(), candidate=candidate, package=package))
        return json.loads(provider.last_request.messages[1].content)["context_package"]

    def test_matches_names_and_particles_without_leaking_unrelated_memories(self):
        """Under: omitted matches or duplicate evidence. Over: prefix and stale hits."""
        base = self.memory("base", "서린", "기존 검색 근거")
        base_item = canonical_memory_item(base)
        package = replace(_package(), micro_evidence=(base_item,),
                          token_estimate_total=base_item.token_estimate,
                          context_budget=ContextBudget(250))
        text = self.render(_candidate(text="서 린은 조용했다. 아린에게 건넸다. 진우석은 떠났다."),
            package, base,
            self.memory("doctor", "아린", "의사 근거", homonym_tag="의사", aspect="직업"),
            self.memory("guard", "아린", "경비 근거", homonym_tag="경비", role="extra"),
            self.memory("extra", "서린", "이전 소속"),
            self.memory("prefix", "진우", "접두 일치 금지"),
            replace(self.memory("stale", "서린", "대체된 근거"), status=MemoryStatus.SUPERSEDED),
            replace(self.memory("foreign", "서린", "외부 근거"), project_id="p2"))
        for expected in ("의사 근거", "경비 근거", "이전 소속", "기존 검색 근거"):
            self.assertEqual(text.count(expected), 1)
        for excluded in ("접두 일치 금지", "대체된 근거", "외부 근거"):
            self.assertNotIn(excluded, text)

    def test_budget_spreads_across_characters_and_keeps_untagged_memory(self):
        """Under: one person/aspect fills budget. Over: a fitting untagged item is lost."""
        voice = self.memory("a", "아린", "첫 말투", aspect="말투")
        same_aspect = self.memory("b", "아린", "둘 말투", aspect="말투")
        untagged = self.memory("c", "아린", "옛 소속")
        supporting = self.memory("d", "서린", "현 직위", aspect="직위")
        other_aspect = self.memory("e", "아린", "고유 능력", aspect="능력")
        budget = sum(canonical_memory_item(record).token_estimate
                     for record in (voice, untagged, supporting, other_aspect))
        candidate = _candidate(text="아린은 서린과 떠났다.")
        package = replace(_package(), context_budget=ContextBudget(budget))
        text = self.render(candidate, package, voice, same_aspect, untagged, supporting, other_aspect)
        for expected in ("첫 말투", "옛 소속", "현 직위", "고유 능력"):
            self.assertIn(expected, text)
        self.assertNotIn("둘 말투", text)
        ample = replace(package, context_budget=ContextBudget(budget * 2))
        self.assertIn("둘 말투", self.render(candidate, ample, voice, same_aspect,
                                                untagged, supporting, other_aspect))


class GateContractTest(unittest.TestCase):
    def test_pass_requires_no_findings(self):
        decision, findings, checked = parse_writing_gate_result(_output())
        self.assertIs(decision, WritingGateDecision.PASS)
        self.assertEqual(findings, ())
        self.assertEqual(checked, ("POV 제한 시점",))

    def test_each_non_pass_decision_is_preserved(self):
        for literal in ("revise", "retrieve_more", "needs_user_review", "block"):
            with self.subTest(literal=literal):
                decision, findings, _ = parse_writing_gate_result(
                    _output([_finding(recommendation=literal)]))
                self.assertEqual(decision.value, literal)
                self.assertEqual(findings[0].recommended_decision.value, literal)

    def test_decision_is_derived_from_the_strongest_finding(self):
        # Schema audit A: the model emits no top-level decision; the server
        # derives it from findings.recommended_decision. Under-strict guard —
        # reinstating a weaker default or a model-decision read fails here.
        findings = [_finding(recommendation="revise"),
                    _finding(recommendation="block", finding_type="pov")]
        decision, _, _ = parse_writing_gate_result(_output(findings))
        self.assertIs(decision, WritingGateDecision.BLOCK)

    def test_model_emitted_top_level_decision_is_rejected(self):
        # Over-strict guard on the narrowed schema, successor of the old
        # priority-mismatch rejection: a legacy top-level "decision" key is
        # rejected by the exact-key check — the server, not the model, owns
        # the decision.
        for literal in ("pass", "revise", "retrieve_more", "block", "review"):
            with self.subTest(literal=literal), self.assertRaisesRegex(
                ValueError, "fields do not match schema"
            ):
                parse_writing_gate_result(json.dumps({
                    "decision": literal, "findings": [],
                    "checked_constraints": []}))

    def test_priority_chain_uses_strongest_finding_at_every_level(self):
        chain = ("revise", "retrieve_more", "needs_user_review", "block")
        for strongest_index, strongest in enumerate(chain):
            findings = [_finding(recommendation=value) for value in
                        chain[:strongest_index + 1]]
            decision, _, _ = parse_writing_gate_result(_output(findings))
            self.assertEqual(decision.value, strongest)

    def test_unknown_literal_and_schema_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_writing_gate_result("not json")
        with self.assertRaises(ValueError):
            parse_writing_gate_result(json.dumps({"findings": []}))

    def test_finding_cannot_recommend_pass(self):
        with self.assertRaises(ValueError):
            parse_writing_gate_result(
                _output([_finding(recommendation="pass")]))

    def test_hard_do_not_use_and_pov_findings_cannot_be_weakened(self):
        invalid_pairs = (
            ("error", "revise"),
            ("error", "retrieve_more"),
            ("error", "needs_user_review"),
            ("warning", "block"),
            ("warning", "revise"),
            ("warning", "retrieve_more"),
            ("warning", "needs_user_review"),
        )
        for finding_type in ("do_not_use", "pov"):
            for severity, recommendation in invalid_pairs:
                with self.subTest(finding_type=finding_type,
                                  severity=severity,
                                  recommendation=recommendation), \
                        self.assertRaisesRegex(ValueError, "blocking errors"):
                    parse_writing_gate_result(_output([_finding(
                        recommendation=recommendation,
                        finding_type=finding_type, severity=severity)]))

    def test_evaluate_is_one_turn_and_returns_structured_result(self):
        provider = _Provider(_output([_finding(
            recommendation="block", finding_type="do_not_use")]))
        result = asyncio.run(_service(provider).evaluate(
            request=_request(), candidate=_candidate(),
            package=_package(do_not_use=("배신을 밝히지 않는다",))))
        self.assertIs(result.decision, WritingGateDecision.BLOCK)
        self.assertEqual(provider.calls, 1)
        self.assertIn("배신을 밝히지 않는다", provider.last_request.messages[1].content)

    def test_evaluate_metered_returns_provider_usage(self):
        provider = _Provider()
        result, usage = asyncio.run(_service(provider).evaluate_metered(
            request=_request(), candidate=_candidate(), package=_package(),
        ))
        self.assertIs(result.decision, WritingGateDecision.PASS)
        self.assertEqual(usage.total_tokens, 2)

    def test_evaluate_metered_invalid_result_carries_usage(self):
        with self.assertRaises(MeteredCallError) as caught:
            asyncio.run(_service(_Provider("bad")).evaluate_metered(
                request=_request(), candidate=_candidate(), package=_package(),
            ))
        self.assertIsInstance(caught.exception.cause, InvalidWritingGateResult)
        self.assertEqual(caught.exception.usage.total_tokens, 2)

    def test_evidence_must_be_grounded_in_candidate_text(self):
        provider = _Provider(_output([_finding(
            recommendation="revise")]))
        with self.assertRaisesRegex(InvalidWritingGateResult, "evidence"):
            asyncio.run(_service(provider).evaluate(
                request=_request(), candidate=_candidate(text="다른 문장."),
                package=_package()))

    def test_cross_project_and_request_mismatch_stop_before_provider(self):
        provider = _Provider()
        for candidate in (_candidate("p2"), WritingCandidate(
                request_id="other", project_id="p1",
                task_type=WritingTaskType.CONTINUE_SCENE,
                output_type=WritingOutputType.DRAFT_PATCH, text="x")):
            with self.assertRaises(WritingGateError):
                asyncio.run(_service(provider).evaluate(
                    request=_request(), candidate=candidate, package=_package()))
        self.assertEqual(provider.calls, 0)

    def test_cross_project_package_stops_before_provider(self):
        provider = _Provider()
        with self.assertRaisesRegex(WritingGateError, "different projects"):
            asyncio.run(_service(provider).evaluate(
                request=_request(), candidate=_candidate(),
                package=_package("p2")))
        self.assertEqual(provider.calls, 0)


class GateStyleFindingTest(unittest.TestCase):
    """증분 3 (D5=A/D6=A): ``style`` findings are ADVISORY. They must be warning
    severity recommending needs_user_review (never error/block/revise), and they are
    EXCLUDED from the decision priority so a candidate whose only findings are style
    still passes — 경고이지 차단 아님, 최종 결정은 사용자. Guards run both directions.
    """

    def _style(self, *, severity="warning", recommendation="needs_user_review"):
        return _finding(finding_type="style", severity=severity,
                        recommendation=recommendation)

    def test_style_only_findings_still_pass(self):
        # The crux of D6: style must NOT escalate the decision. If style were in the
        # priority max, decision would be needs_user_review and pass would reject —
        # this test fails then. The finding stays surfaced for the author to notice.
        decision, findings, _ = parse_writing_gate_result(
            _output([self._style()]))
        self.assertIs(decision, WritingGateDecision.PASS)
        self.assertEqual(len(findings), 1)
        self.assertIs(findings[0].finding_type, WritingGateFindingType.STYLE)

    def test_style_does_not_lift_a_non_style_decision(self):
        # style alongside a continuity revise: the decision follows continuity only.
        decision, _, _ = parse_writing_gate_result(_output([
            _finding(finding_type="continuity", severity="error",
                     recommendation="revise"),
            self._style(),
        ]))
        self.assertIs(decision, WritingGateDecision.REVISE)

    def test_style_is_carried_but_not_decision_driving_under_block(self):
        # do_not_use(block) drives; style rides along in findings, decision=block.
        decision, findings, _ = parse_writing_gate_result(_output([
            _finding(finding_type="do_not_use", severity="error",
                     recommendation="block"),
            self._style(),
        ]))
        self.assertIs(decision, WritingGateDecision.BLOCK)
        self.assertIn(WritingGateFindingType.STYLE,
                      {f.finding_type for f in findings})

    def test_style_must_be_warning_not_error(self):
        # under-strict: a style finding may not masquerade as a blocking error.
        with self.assertRaises(ValueError):
            parse_writing_gate_result(
                _output([self._style(severity="error")]))

    def test_style_may_only_recommend_needs_user_review(self):
        # over-strict: warning-only·자동 revise 제외·block 없음 locked at parse.
        for rec in ("block", "revise", "retrieve_more"):
            with self.subTest(recommendation=rec):
                with self.assertRaises(ValueError):
                    parse_writing_gate_result(
                        _output([self._style(recommendation=rec)]))

    def test_style_does_not_suppress_a_non_style_needs_user_review(self):
        # hardening (D5): style is advisory, but a genuine non-style
        # needs_user_review finding must still drive the decision even when style
        # rides along. If style's advisory nature wrongly swallowed every
        # needs_user_review (or the non-style finding were dropped from the
        # priority max), decision would drop to pass and this re-fails.
        decision, findings, _ = parse_writing_gate_result(_output(
            [_finding(finding_type="continuity", severity="warning",
                      recommendation="needs_user_review"),
             self._style()],
        ))
        self.assertIs(decision, WritingGateDecision.NEEDS_USER_REVIEW)
        self.assertEqual(len(findings), 2)


class GateFenceStrippingTest(unittest.TestCase):
    """Markdown code-fence normalization (D2=A root-cause fix, SoT v1.6.83).

    A model may wrap an otherwise-valid Gate JSON object in a ``\\`\\`\\`json``
    fence. ``json_object`` strips a whole-content fence before parsing; the
    strict schema/enum/priority/evidence checks are unchanged. Both directions
    locked: fenced valid JSON must parse (under-strict — removing the strip
    re-fails the B2b ``invalid_gate_result`` 502), and fenced invalid JSON must
    still be rejected (over-strict — the strip normalizes format, not contract).
    """

    @staticmethod
    def _fence(inner, tag="json"):
        return f"```{tag}\n{inner}\n```"

    def test_fenced_valid_json_is_parsed(self):
        # under-strict: without the strip this raises JSONDecodeError (the B2b
        # invalid_gate_result 502). With the strip the valid object parses.
        decision, findings, checked = parse_writing_gate_result(
            self._fence(_output()))
        self.assertIs(decision, WritingGateDecision.PASS)
        self.assertEqual(findings, ())
        self.assertEqual(checked, ("POV 제한 시점",))

    def test_bare_and_other_language_tags_are_stripped(self):
        for tag in ("", "text", "json"):
            with self.subTest(tag=tag):
                decision, _, _ = parse_writing_gate_result(
                    self._fence(_output(), tag=tag))
                self.assertIs(decision, WritingGateDecision.PASS)

    def test_unfenced_content_is_unchanged(self):
        # No fence → behaviour identical to before the strip.
        decision, _, _ = parse_writing_gate_result(_output())
        self.assertIs(decision, WritingGateDecision.PASS)

    def test_fenced_surrounding_whitespace_is_tolerated(self):
        decision, _, _ = parse_writing_gate_result(
            "  \n" + self._fence(_output()) + "\n  ")
        self.assertIs(decision, WritingGateDecision.PASS)

    def test_fence_does_not_weaken_schema_check(self):
        # over-strict: a rogue key inside a fence is still rejected exactly as
        # an unfenced rogue key would be. The strip normalizes format only.
        rogue = json.dumps({"findings": [],
                            "checked_constraints": ["POV 제한 시점"],
                            "rogue_key": "schema violation"}, ensure_ascii=False)
        with self.assertRaisesRegex(ValueError, "fields do not match schema"):
            parse_writing_gate_result(self._fence(rogue))

    def test_fence_does_not_weaken_decision_key_rejection(self):
        # Successor of the old fenced priority-mismatch cell (schema audit A:
        # the model emits no top-level decision): a fenced legacy decision key
        # is still rejected exactly as an unfenced one would be.
        fenced = self._fence(json.dumps({
            "decision": "block", "findings": [], "checked_constraints": []}))
        with self.assertRaisesRegex(ValueError, "fields do not match schema"):
            parse_writing_gate_result(fenced)

    def test_fence_around_non_json_still_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be JSON"):
            parse_writing_gate_result(self._fence("not json at all"))

    def test_gate_service_accepts_fenced_valid_output(self):
        # Full service path: the provider returns a fenced valid pass; the Gate
        # strips and evaluates normally in one turn (no repair needed).
        provider = _Provider(self._fence(_output()))
        result = asyncio.run(_service(provider).evaluate(
            request=_request(), candidate=_candidate(), package=_package()))
        self.assertIs(result.decision, WritingGateDecision.PASS)
        self.assertEqual(provider.calls, 1)

    def test_fence_does_not_weaken_evidence_containment(self):
        # over-strict at the service level: a fenced finding whose evidence is
        # absent from the candidate still fails the grounding check post-strip.
        provider = _Provider(self._fence(_output([_finding(
            recommendation="revise")])))
        with self.assertRaisesRegex(InvalidWritingGateResult, "evidence"):
            asyncio.run(_service(provider).evaluate(
                request=_request(), candidate=_candidate(text="다른 문장."),
                package=_package()))


class _Context:
    def __init__(self, package=None, *, error=None):
        self.package = package or _package()
        self.error = error
    async def build_context_package(self, request):
        if self.error is not None:
            raise self.error
        return replace(self.package, project_id=request.project_id,
                       context_budget=request.context_budget)


class WritingGateApiTest(unittest.TestCase):
    def _client(self, provider=None, *, with_context=True, with_gate=True,
                context_error=None, llm_call_audit_service=None):
        templates = PromptTemplateService(InMemoryPromptTemplateRepository())
        seed_writing_gate_template(templates)
        # Mirrors _default_writing_gate_service: the real assembly wraps the
        # provider for observability (seam C), so a harness that skips the
        # wrapper would test a shape that is never deployed.
        gate = (WritingGateService(
            ObservedProvider(provider or _Provider(),
                             call_site=LlmCallSite.WRITING_GATE),
            prompt_templates=templates) if with_gate else None)
        app = create_app(service=CoreSotService(InMemoryCoreSotRepository()),
            context_search_service=(_Context(error=context_error)
                                    if with_context else None),
            writing_gate_service=gate,
            llm_call_audit_service=llm_call_audit_service)
        authenticate(app)
        async def setup():
            transport = httpx.ASGITransport(app=app)
            client = httpx.AsyncClient(transport=transport, base_url="http://test")
            project = (await client.post("/projects", json={"name": "Novel"})).json()["id"]
            return client, project
        return asyncio.run(setup())

    def _post(self, client, project, **overrides):
        payload = {
            "request_id": "wr1", "instruction": "이어서 써줘",
            "candidate_text": "아린은 문을 열었다."
        }
        payload.update(overrides)
        return asyncio.run(client.post(
            f"/projects/{project}/writing/gate", json=payload))

    def test_gate_returns_structured_result(self):
        client, project = self._client(_Provider(_output(
            [_finding(recommendation="revise")])))
        response = self._post(client, project)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decision"], "revise")
        self.assertEqual(response.json()["findings"][0]["type"], "continuity")
        asyncio.run(client.aclose())

    def test_default_gate_uses_candidate_character_memories(self):
        """Under: normal assembly drops extra evidence. Over: normal verdict still passes."""
        provider = _Provider()
        repository = InMemoryMemoryRepository()
        with patch.dict(os.environ, {"LLM_GATEWAY_BASE_URL": "http://test"}), patch(
            "services.application.app.main.GatewayGenerateProvider", return_value=provider,
        ):
            app = create_app(service=CoreSotService(InMemoryCoreSotRepository()),
                context_search_service=_Context(), memory_service=MemoryService(repository))
        authenticate(app)

        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                project = (await client.post("/projects", json={"name": "Novel"})).json()["id"]
                repository.put_memory(replace(
                    GateCharacterMemoryTest.memory("ally", "아린", "조연의 승인된 기억"),
                    project_id=project,
                ))
                return await client.post(f"/projects/{project}/writing/gate", json={
                    "request_id": "wr1", "instruction": "이어서 써줘",
                    "candidate_text": "아린은 문을 열었다.",
                })

        response = asyncio.run(run())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decision"], "pass")
        self.assertIn("조연의 승인된 기억", provider.last_request.messages[1].content)

    def test_invalid_model_output_is_502_not_success(self):
        client, project = self._client(_Provider("bad"))
        self.assertEqual(self._post(client, project).status_code, 502)
        asyncio.run(client.aclose())

    def test_provider_timeout_is_504_and_other_fault_is_502(self):
        # K-3(오너 2026-07-30): 창 가드 거부는 **400**이다 — 상류 장애가 아니라 요청이 창을
        # 넘은 것이므로. 이 셀은 `_provider_error_status` 헬퍼가 이 endpoint에 **실제로
        # 배선돼 있는지**까지 본다(헬퍼 유닛 셀만 있으면 배선이 빠져도 green이다).
        for code, expected in ((ProviderErrorCode.TIMEOUT, 504),
                               (ProviderErrorCode.UNAVAILABLE, 502),
                               (ProviderErrorCode.CONTEXT_WINDOW_EXCEEDED, 400)):
            provider = _Provider(error=ProviderError(
                code=code, message="down", retryable=True, provider="gateway"))
            client, project = self._client(provider)
            self.assertEqual(self._post(client, project).status_code, expected)
            asyncio.run(client.aclose())

    def test_missing_project_is_404(self):
        client, _ = self._client()
        self.assertEqual(self._post(client, "ghost").status_code, 404)
        asyncio.run(client.aclose())

    def test_missing_dependencies_are_503(self):
        client, project = self._client(with_context=False)
        self.assertEqual(self._post(client, project).status_code, 503)
        asyncio.run(client.aclose())

    def test_invalid_inputs_are_400(self):
        client, project = self._client()
        for overrides in ({"instruction": "   "},
                          {"candidate_text": "   "},
                          {"task_type": "revise"}):
            with self.subTest(overrides=overrides):
                self.assertEqual(
                    self._post(client, project, **overrides).status_code, 400)
        asyncio.run(client.aclose())

    def test_context_search_failures_map_to_504_and_502(self):
        cases = (
            (ContextSearchBudgetExceeded("budget"), 504),
            (ContextSearchFailed(ContextSearchErrorType.BACKEND_ERROR, "down"),
             502),
        )
        for error, expected in cases:
            client, project = self._client(context_error=error)
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self._post(client, project).status_code, expected)
            asyncio.run(client.aclose())
        client, project = self._client(with_gate=False)
        self.assertEqual(self._post(client, project).status_code, 503)
        asyncio.run(client.aclose())


class WritingGateEnvelopeKeyTest(unittest.TestCase):
    """C0 exact-key safety net for the gate envelope (SoT v1.7.1, D3=A).

    Pins the COMPLETE key set of ``_writing_gate_payload`` and its nested
    findings before ``response_model=WritingGatePayload`` is applied, so a
    too-narrow model bites here instead of silently dropping a field.
    """

    def test_gate_envelope_keys_are_complete(self):
        client, project = WritingGateApiTest()._client(_Provider(_output(
            [_finding(recommendation="revise")])))
        body = WritingGateApiTest()._post(client, project).json()
        self.assertEqual(set(body), {
            "request_id", "project_id", "decision", "findings",
            "checked_constraints", "evaluated_by_model",
        })
        self.assertEqual(set(body["findings"][0]), {
            "type", "severity", "message", "evidence", "recommended_decision",
        })
        asyncio.run(client.aclose())


class _FailingAuditRepository:
    """Audit store that is down. ``list_for_project`` still answers so a test
    can prove nothing was recorded rather than that the read also blew up."""

    def __init__(self, error=None):
        self.error = error or RuntimeError("llm call audit store is down")
        self.attempts = 0

    def add(self, call):
        self.attempts += 1
        raise self.error

    def list_for_project(self, project_id):
        return ()


class WritingGateObservabilityTest(unittest.TestCase):
    """Observability KPI 증분 4 — the ``writing_gate`` call site.

    SoT §"LLM 파이프라인 관측(KPI)": every LLM call leaves one append-only
    record, and the record is isolated from the request hot path.
    """

    def _client(self, provider=None, *, repository=None, **kwargs):
        repo = repository if repository is not None else InMemoryLlmCallAuditRepository()
        audit = LlmCallAuditService(repo)
        client, project = WritingGateApiTest()._client(
            provider, llm_call_audit_service=audit, **kwargs)
        return client, project, audit

    def _post(self, client, project, **overrides):
        return WritingGateApiTest()._post(client, project, **overrides)

    def test_successful_gate_call_is_recorded_with_its_derived_quality_score(self):
        # Under-strict guard: drop the success record and this fails. Pins every
        # field the KPI aggregation (증분 5) reads, not just that "a row exists".
        client, project, audit = self._client(_Provider(_output(
            [_finding(recommendation="revise")])))
        self.assertEqual(self._post(client, project).status_code, 200)
        calls = audit.list_calls(project)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call.call_site, LlmCallSite.WRITING_GATE.value)
        self.assertEqual(call.outcome, LlmCallOutcome.SUCCESS.value)
        # The workflow tie-back the KPI groups by: the writing request_id.
        self.assertEqual(call.correlation_id, "wr1")
        self.assertEqual(call.project_id, project)
        self.assertEqual(call.model, "fake-gate")
        # The decision recorded here is the server-derived one (schema audit A).
        self.assertEqual(call.decision, WritingGateDecision.REVISE.value)
        self.assertEqual(call.gate_quality_score, 0.3)
        # _Provider bills TokenUsage(1, 1); a plain ``evaluate`` call would have
        # discarded this and left 0, which is what the metered form is here for.
        self.assertEqual(call.total_tokens, 2)
        self.assertGreaterEqual(call.latency_ms, 0)
        self.assertIsNone(call.error_type)
        asyncio.run(client.aclose())

    def test_every_gate_decision_records_its_contract_score(self):
        # The score literals are contract (SoT §관측 KPI). Parametrized over the
        # whole decision enum so a new decision without a mapping bites here.
        expected = {"pass": 1.0, "needs_user_review": 0.6, "retrieve_more": 0.5,
                    "revise": 0.3, "block": 0.0}
        self.assertEqual(set(expected),
                         {d.value for d in WritingGateDecision})
        for literal, score in expected.items():
            with self.subTest(decision=literal):
                findings = ([] if literal == "pass"
                            else [_finding(recommendation=literal)])
                client, project, audit = self._client(
                    _Provider(_output(findings)))
                self.assertEqual(self._post(client, project).status_code, 200)
                call = audit.list_calls(project)[0]
                self.assertEqual(call.decision, literal)
                self.assertEqual(call.gate_quality_score, score)
                asyncio.run(client.aclose())

    def test_provider_failure_is_recorded_and_keeps_its_status(self):
        # A failed call is still a call. Recording only successes would make the
        # 증분 5 success/failure rate a constant 100%.
        for code, expected in ((ProviderErrorCode.TIMEOUT, 504),
                               (ProviderErrorCode.UNAVAILABLE, 502)):
            with self.subTest(code=code.value):
                client, project, audit = self._client(_Provider(
                    error=ProviderError(code=code, message="down",
                                        retryable=True, provider="gateway")))
                self.assertEqual(self._post(client, project).status_code, expected)
                call = audit.list_calls(project)[0]
                self.assertEqual(call.outcome, LlmCallOutcome.PROVIDER_ERROR.value)
                # The provider taxonomy is preserved, not flattened to "error".
                self.assertEqual(call.error_type, code.value)
                self.assertIsNone(call.decision)
                self.assertIsNone(call.gate_quality_score)
                self.assertEqual(call.total_tokens, 0)
                asyncio.run(client.aclose())

    def test_parse_failure_records_the_tokens_that_were_really_spent(self):
        # The provider answered and domain parsing rejected it: the tokens were
        # burned. This is the case ``evaluate`` throws away and ``evaluate_metered``
        # carries on MeteredCallError.
        client, project, audit = self._client(_Provider("bad"))
        self.assertEqual(self._post(client, project).status_code, 502)
        call = audit.list_calls(project)[0]
        self.assertEqual(call.outcome, LlmCallOutcome.PARSE_ERROR.value)
        self.assertEqual(call.error_type, "InvalidWritingGateResult")
        self.assertEqual(call.total_tokens, 2)
        self.assertIsNone(call.gate_quality_score)
        asyncio.run(client.aclose())

    def test_rejections_before_the_provider_is_called_record_nothing(self):
        # Over-strict guard. Every one of these fails before the gate provider
        # runs, so recording them would inflate the call count and corrupt every
        # rate derived from it.
        cases = (
            ("context_search_failed",
             dict(context_error=ContextSearchFailed(
                 ContextSearchErrorType.BACKEND_ERROR, "es down")), 502),
            ("context_budget_exceeded",
             dict(context_error=ContextSearchBudgetExceeded("over budget")), 504),
        )
        for name, kwargs, expected in cases:
            with self.subTest(case=name):
                client, project, audit = self._client(**kwargs)
                self.assertEqual(self._post(client, project).status_code, expected)
                self.assertEqual(audit.list_calls(project), ())
                asyncio.run(client.aclose())
        # Bad task_type is rejected at the request boundary, likewise pre-call.
        client, project, audit = self._client()
        self.assertEqual(
            self._post(client, project, task_type="nope").status_code, 400)
        self.assertEqual(audit.list_calls(project), ())
        asyncio.run(client.aclose())

    def test_audit_write_failure_does_not_break_the_gate_response(self):
        # SoT §관측 KPI 격리 조항, under-strict direction: observing a request
        # must never be able to fail it.
        repo = _FailingAuditRepository()
        client, project, _ = self._client(repository=repo)
        response = self._post(client, project)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decision"], "pass")
        self.assertEqual(repo.attempts, 1)
        asyncio.run(client.aclose())

    @unittest.skipIf(_STORAGE_FAILURE is None, "pymongo not installed")
    def test_audit_storage_failure_does_not_surface_as_a_503(self):
        # Over-strict guard against the specific way this could regress: the
        # app-wide storage handler (SoT v1.7.38) turns any escaping pymongo
        # error into a 503, so a narrower isolation boundary here would convert
        # a perfectly good 200 into "canonical store is down".
        repo = _FailingAuditRepository(_STORAGE_FAILURE("audit mongo unreachable"))
        client, project, _ = self._client(repository=repo)
        response = self._post(client, project)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(repo.attempts, 1)
        asyncio.run(client.aclose())


class GateMessageLanguageTest(unittest.TestCase):
    """v3 (2026-12-07 적대 원고 시험): 지적 문구 7회 중 3회가 영어·로마자 이름이었고,
    "마이크로 에비던스" 같은 내부 용어와 맥락에 없는 근거가 나왔다."""

    def test_prompt_asks_for_korean_author_facing_messages(self):
        # under-strict: 규칙을 빼면 실패한다.
        from services.application.app.writing.gate_prompt import (
            WRITING_GATE_PROMPT_VERSION, WRITING_GATE_TEMPLATE,
        )
        self.assertEqual(WRITING_GATE_PROMPT_VERSION, "writing_gate_v5")
        for phrase in ("in Korean", "never romanized", "micro evidence",
                       '"작품 기억"', "do not invent a fact"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, WRITING_GATE_TEMPLATE)

    def test_the_decision_contract_is_unchanged(self):
        # over-strict: 언어 규칙을 더하며 판정 규칙·JSON 계약을 잃지 않는다.
        from services.application.app.writing.gate_prompt import WRITING_GATE_TEMPLATE
        for phrase in ("findings: array of objects with exactly type, severity, "
                       "message, evidence, recommended_decision",
                       "block > needs_user_review > retrieve_more > revise > pass",
                       "quote a short exact verbatim excerpt from candidate.text in evidence"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, WRITING_GATE_TEMPLATE)

    def test_v5_sharpens_retrieve_more_later_changes_and_verbatim_evidence(self):
        # Normal later-time changes and compatible actions pass; unverified
        # established-canon reveals trigger retrieve_more; same-moment
        # contradictions still revise; evidence must come verbatim from candidate.text.
        from services.application.app.writing.gate_prompt import WRITING_GATE_TEMPLATE
        for phrase in (
            "same entity, story time, and narrative perspective",
            "An explained change at a later story time (promotion, change of affiliation, change of possession)",
            "Pass it without a finding, even if the new rank or state skips levels",
            "Evaluate a flashback against its own time",
            "is not necessarily a fact asserted by the narration",
            "Ordinary new actions and local scene details that fit the approved facts need no finding",
            "asserts or reveals an established story fact",
            "use retrieve_more rather than passing it as a new detail",
            "never from draft_excerpt, with no added quotation marks or ellipsis",
            "same story moment is continuity with revise",
            "Reserve block for hard do_not_use or explicit POV violations",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, WRITING_GATE_TEMPLATE)

    def test_the_request_carries_the_v5_version(self):
        provider = _Provider()
        asyncio.run(_service(provider).evaluate(
            request=_request(), candidate=_candidate(), package=_package()))
        self.assertEqual(provider.last_request.messages[0].content.count("in Korean"), 1)
        self.assertIn('"prompt_version":"writing_gate_v5"',
                      provider.last_request.messages[1].content)


class GateDraftExcerptCharacterCoverageTest(unittest.TestCase):
    """D2 coverage when a continuation omits the character's name from candidate.text
    (e.g. pronoun/object continuation such as retrieve_more_missing_canon)."""

    def _memory_with(self, *entries):
        from services.application.app.analysis.models import (
            AnalysisCandidateType,
            AnalysisProvenance,
        )
        from services.application.app.memory.models import (
            MemoryEntry,
            MemoryStatus,
            PromotionMode,
        )
        from services.application.app.memory.service import (
            InMemoryMemoryRepository,
            MemoryService,
        )
        repo = InMemoryMemoryRepository()
        for idx, (name, aspect, obs) in enumerate(entries, start=1):
            repo.put_memory(MemoryEntry(
                id=f"mem-{idx}",
                project_id="p1",
                memory_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
                status=MemoryStatus.CANONICAL,
                provenance=AnalysisProvenance.SOURCE_OBSERVED,
                confidence=0.95,
                source_ref_ids=(f"sr-{idx}",),
                payload={"name": name, "aspect": aspect, "observation": obs},
                version=1,
                analysis_job_id="job-1",
                source_candidate_id=f"cand-{idx}",
                promotion_mode=PromotionMode.MANUAL,
                applied_threshold=None,
            ))
        return MemoryService(repo)

    def test_includes_character_memory_named_only_in_draft_excerpt(self):
        # Under-strict: dropping draft_excerpt from add_character_evidence fails here.
        from services.application.app.context_search.models import ContextBudget
        memory = self._memory_with(
            ("민아", "소지품", "민아는 파란 편지를 갖고 있다."),
        )
        provider = _Provider()
        templates = PromptTemplateService(InMemoryPromptTemplateRepository())
        seed_writing_gate_template(templates)
        gate = WritingGateService(provider, prompt_templates=templates, memory=memory)
        pkg = ContextPackage(
            project_id="p1",
            purpose=ContextSearchPurpose.WRITING_CONTEXT,
            macro_items=(),
            micro_evidence=(),
            constraints=(),
            do_not_use=(),
            token_estimate_total=0,
            degraded=False,
            context_budget=ContextBudget(max_tokens=4096),
        )
        req = WritingRequest(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            instruction="편지의 발신인을 드러내며 이어 써줘.",
            draft_excerpt="민아는 파란 편지를 주머니에 넣었다.",
        )
        cand = WritingCandidate(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            output_type=WritingOutputType.DRAFT_PATCH,
            text="파란 편지의 발신인은 오래전에 떠난 준호였다.",
        )
        asyncio.run(gate.evaluate(request=req, candidate=cand, package=pkg))
        sent = provider.last_request.messages[1].content
        self.assertIn("민아는 파란 편지를 갖고 있다.", sent)

    def test_candidate_character_keeps_priority_over_draft_excerpt_only_character(self):
        # Over-strict: putting draft_excerpt before candidate.text flips priority.
        from services.application.app.context_search.models import ContextBudget
        from services.application.app.context_search.service import canonical_memory_item
        memory = self._memory_with(
            ("민아", "소지품", "민아는 파란 편지를 갖고 있다."),
            ("로하", "직급", "로하는 등대국의 3급 서기관이었다."),
        )
        # Budget large enough for exactly one memory item.
        one_item_tokens = canonical_memory_item(memory.list_memories(project_id="p1")[1]).token_estimate
        provider = _Provider()
        templates = PromptTemplateService(InMemoryPromptTemplateRepository())
        seed_writing_gate_template(templates)
        gate = WritingGateService(provider, prompt_templates=templates, memory=memory)
        pkg = ContextPackage(
            project_id="p1",
            purpose=ContextSearchPurpose.WRITING_CONTEXT,
            macro_items=(),
            micro_evidence=(),
            constraints=(),
            do_not_use=(),
            token_estimate_total=0,
            degraded=False,
            context_budget=ContextBudget(max_tokens=one_item_tokens),
        )
        req = WritingRequest(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            instruction="이어 써줘.",
            draft_excerpt="민아는 멀리서 지켜보았다.",
        )
        cand = WritingCandidate(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            output_type=WritingOutputType.DRAFT_PATCH,
            text="로하는 새 인장을 받아 들었다.",
        )
        asyncio.run(gate.evaluate(request=req, candidate=cand, package=pkg))
        sent = provider.last_request.messages[1].content
        self.assertIn("로하는 등대국의 3급 서기관이었다.", sent)
        self.assertNotIn("민아는 파란 편지를 갖고 있다.", sent)


if __name__ == "__main__":
    unittest.main()
