"""Repair-chain observability regression suite (Option A).

Brief: ``docs/plans/observability-repair-chain-decisions.md``.
Locks every verification criterion in both directions:
- All five repair-capable parsers record ``finish_reason``, ``repair_attempt``
  (0 initial / 1 repair), and ``repair_parent_call_id`` across:
  1) ``length -> repair success``
  2) ``length -> repair parse failure``
  3) ``stop -> repair success`` (over-strict: must NOT be counted as length repair)
- No raw prose, prompt, response content, parser error message, or API key is
  persisted in the Mongo audit document.
- Independent same-site calls sharing one ``correlation_id`` never cross-link.
- Non-repair sites record ``finish_reason`` with ``repair_attempt=None``.
- ``_fold`` produces identical per-site length-repair metrics for per-project
  and global KPI read-outs, handles legacy records without the new fields, and
  preserves ``None`` for ``length_repair_tokens`` when every length repair
  ended in ``provider_error``.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime

from services.application.app.analysis.compare import InvalidJudgeResult
from services.application.app.analysis.compare_judge import (
    TerminalJsonCompareJudge,
    seed_analysis_compare_template,
)
from services.application.app.analysis.extractor import (
    AnalysisExtractionError,
    VersionedPromptAnalysisExtractionAdapter,
)
from services.application.app.analysis.identity_judge import (
    TerminalJsonIdentityJudge,
    seed_analysis_identity_judge_template,
)
from services.application.app.analysis.identity_judging import (
    InvalidIdentityJudgement,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
    SnapshotText,
)
from services.application.app.analysis.prompt_templates import (
    InMemoryPromptTemplateRepository,
    PromptTemplateService,
)
from services.application.app.context_search.models import (
    ContextNeed,
    ContextSearchPurpose,
    ContextSearchRequest,
)
from services.application.app.context_search.planner import (
    TerminalJsonSearchPlanner,
    seed_context_search_plan_template,
)
from services.application.app.context_search.service import ContextSearchFailed
from services.application.app.core_sot.models import SourceRef
from services.application.app.memory.models import (
    MemoryEntry,
    MemoryStatus,
    PromotionMode,
)
from services.application.app.observability.kpi import (
    aggregate_global_kpi,
    aggregate_kpi,
)
from services.application.app.observability.llm_call_audit import (
    InMemoryLlmCallAuditRepository,
    LlmCallAuditService,
    LlmCallOutcome,
    LlmCallSite,
    StoredLlmCall,
)
from services.application.app.observability.llm_call_audit_mongo import _doc
from services.application.app.observability.llm_call_scope import (
    ObservedProvider,
    llm_call_scope,
)
from services.application.app.writing.gate import (
    WritingGateService,
    seed_writing_gate_template,
)
from services.application.app.writing.metering import MeteredCallError
from services.application.app.writing.models import (
    WritingCandidate,
    WritingGateDecision,
    WritingGateFinding,
    WritingGateFindingType,
    WritingGateResult,
    WritingGateSeverity,
    WritingOutputType,
    WritingRequest,
    WritingTaskType,
)
from services.application.app.writing.retrieval import (
    InvalidWritingRetrievalPlan,
    TerminalJsonWritingRetrievalPlanner,
    seed_writing_retrieval_template,
)
from services.llm_gateway.app.errors import ProviderError, ProviderErrorCode
from services.llm_gateway.app.provider import GenerationResult, TokenUsage


class _ScriptedProvider:
    """Returns scripted (content, finish_reason, tokens) tuples or raises."""

    def __init__(self, *responses) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        content, finish_reason, prompt_tokens, completion_tokens = item
        return GenerationResult(
            model="fake-model",
            content=content,
            finish_reason=finish_reason,
            usage=TokenUsage(prompt_tokens, completion_tokens),
        )


def _audit() -> LlmCallAuditService:
    ids = iter(f"llmc:{i}" for i in range(1, 100))
    ticks = iter(
        datetime(2026, 12, 8, 12, 0, i, tzinfo=UTC) for i in range(1, 100)
    )
    return LlmCallAuditService(
        InMemoryLlmCallAuditRepository(),
        clock=lambda: next(ticks),
        id_factory=lambda: next(ids),
    )


def _templates() -> PromptTemplateService:
    svc = PromptTemplateService(InMemoryPromptTemplateRepository())
    svc.seed_analysis_extract_v11()
    seed_analysis_compare_template(svc)
    seed_analysis_identity_judge_template(svc)
    seed_context_search_plan_template(svc)
    seed_writing_retrieval_template(svc)
    seed_writing_gate_template(svc)
    return svc


class _Catalog:
    def __init__(self, refs: tuple[SourceRef, ...]) -> None:
        self._refs = refs

    def list_source_refs(self, *, project_id: str, snapshot_id: str):
        return self._refs


def _source_ref() -> SourceRef:
    return SourceRef(
        id="sr-1",
        project_id="p1",
        snapshot_id="snap-1",
        block_id="blk-1",
        start_offset=0,
        end_offset=10,
        quote="비밀 원고 본문",
        content_hash="h1",
    )


def _snapshot() -> SnapshotText:
    return SnapshotText(
        project_id="p1",
        snapshot_id="snap-1",
        raw_text="비밀 원고 본문이다.",
        content_hash="h1",
        block_ids=("blk-1",),
    )


def _candidate(cid: str = "cand-1", name: str = "민아") -> AnalysisCandidate:
    return AnalysisCandidate(
        id=cid,
        project_id="p1",
        job_id="job-1",
        task_id="task-1",
        candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
        action=AnalysisCandidateAction.CREATE,
        status=AnalysisCandidateStatus.NEEDS_REVIEW,
        provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.9,
        source_ref_ids=("sr-1",),
        payload={"name": name, "observation": "파란 편지를 갖고 있다."},
    )


def _memory() -> MemoryEntry:
    return MemoryEntry(
        id="mem-1",
        project_id="p1",
        memory_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
        status=MemoryStatus.CANONICAL,
        provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.9,
        source_ref_ids=("sr-1",),
        payload={"name": "민아", "observation": "열쇠를 갖고 있다."},
        version=1,
        analysis_job_id="job-1",
        source_candidate_id="cand-0",
        promotion_mode=PromotionMode.MANUAL,
        applied_threshold=None,
    )


def _valid_output_for(site: LlmCallSite) -> str:
    if site is LlmCallSite.ANALYSIS_EXTRACTOR:
        return json.dumps({
            "candidates": [{
                "candidate_type": "character_observation",
                "provenance": "source_observed",
                "confidence": 0.9,
                "source_anchors": [{"source_ref_index": 0}],
                "payload": {"name": "민아", "observation": "등장했다."},
            }]
        })
    if site is LlmCallSite.COMPARE_JUDGE:
        return json.dumps({"action": "add_evidence", "rationale": "보강됨"})
    if site is LlmCallSite.IDENTITY_JUDGE:
        return json.dumps({"verdict": "same", "rationale": "동일 인물"})
    if site is LlmCallSite.QUERY_PLANNER:
        return json.dumps({"steps": []})
    if site is LlmCallSite.WRITING_RETRIEVAL_PLANNER:
        return json.dumps({"query": "민아 편지", "needs": ["canonical_memory"]})
    raise AssertionError(f"unexpected site: {site}")


def _expected_error_for(site: LlmCallSite) -> type[Exception]:
    return {
        LlmCallSite.ANALYSIS_EXTRACTOR: AnalysisExtractionError,
        LlmCallSite.COMPARE_JUDGE: InvalidJudgeResult,
        LlmCallSite.IDENTITY_JUDGE: InvalidIdentityJudgement,
        LlmCallSite.QUERY_PLANNER: ContextSearchFailed,
        LlmCallSite.WRITING_RETRIEVAL_PLANNER: MeteredCallError,
    }[site]


async def _invoke_site(site: LlmCallSite, provider: ObservedProvider):
    templates = _templates()
    if site is LlmCallSite.ANALYSIS_EXTRACTOR:
        adapter = VersionedPromptAnalysisExtractionAdapter(
            provider,
            prompt_templates=templates,
            source_ref_catalog=_Catalog((_source_ref(),)),
        )
        return await adapter.extract(_snapshot())
    if site is LlmCallSite.COMPARE_JUDGE:
        judge = TerminalJsonCompareJudge(provider, prompt_templates=templates)
        return await judge.judge(candidate=_candidate(), memory=_memory())
    if site is LlmCallSite.IDENTITY_JUDGE:
        judge = TerminalJsonIdentityJudge(provider, prompt_templates=templates)
        return await judge.judge(
            left=_candidate("cand-1"), right=_candidate("cand-2")
        )
    if site is LlmCallSite.QUERY_PLANNER:
        planner = TerminalJsonSearchPlanner(provider, prompt_templates=templates)
        from services.application.app.context_search.models import ContextBudget
        req = ContextSearchRequest(
            project_id="p1",
            purpose=ContextSearchPurpose.WRITING_CONTEXT,
            query="민아",
            needs=(ContextNeed.CANONICAL_MEMORY,),
            current_position=None,
            context_budget=ContextBudget(max_tokens=1024),
        )
        return await planner.build_plan(req)
    if site is LlmCallSite.WRITING_RETRIEVAL_PLANNER:
        planner = TerminalJsonWritingRetrievalPlanner(
            provider, prompt_templates=templates
        )
        req = WritingRequest(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            instruction="이어 써줘",
            draft_excerpt="민아는 서 있었다.",
        )
        cand = WritingCandidate(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            output_type=WritingOutputType.DRAFT_PATCH,
            text="민아는 편지를 꺼냈다.",
        )
        gate = WritingGateResult(
            request_id="req-1",
            project_id="p1",
            decision=WritingGateDecision.RETRIEVE_MORE,
            findings=(
                WritingGateFinding(
                    finding_type=WritingGateFindingType.CONTINUITY,
                    severity=WritingGateSeverity.ERROR,
                    message="근거 부족",
                    evidence="편지를 꺼냈다.",
                    recommended_decision=WritingGateDecision.RETRIEVE_MORE,
                ),
            ),
            checked_constraints=(),
            evaluated_by_model="fake",
        )
        return await planner.plan_metered(
            request=req, candidate=cand, gate=gate
        )
    raise AssertionError(f"unexpected site: {site}")


_REPAIR_SITES = (
    LlmCallSite.ANALYSIS_EXTRACTOR,
    LlmCallSite.COMPARE_JUDGE,
    LlmCallSite.IDENTITY_JUDGE,
    LlmCallSite.QUERY_PLANNER,
    LlmCallSite.WRITING_RETRIEVAL_PLANNER,
)

_FORBIDDEN_DOC_KEYS = frozenset({
    "content", "prompt", "raw_text", "parser_error",
    "invalid_output", "api_key", "messages",
})


class FiveRepairParsersObservabilityTest(unittest.TestCase):
    """Covers all 5 repair parsers across length-recovered, length-failed, and stop-recovered."""

    def test_length_then_repair_success_across_all_five_sites(self):
        # Under-strict: removing finish_reason or repair_parent linking fails here.
        secret_sentinel = "TRUNCATED_RAW_PROSE_SENTINEL"
        for site in _REPAIR_SITES:
            with self.subTest(site=site.value):
                audit = _audit()
                provider = ObservedProvider(
                    _ScriptedProvider(
                        (f"{secret_sentinel}{{", "length", 50, 200),
                        (_valid_output_for(site), "stop", 60, 40),
                    ),
                    call_site=site,
                )
                with llm_call_scope(audit, project_id="p1", correlation_id="corr-1"):
                    asyncio.run(_invoke_site(site, provider))

                calls = sorted(audit.list_calls("p1"), key=lambda c: c.created_at)
                self.assertEqual(len(calls), 2)
                initial, repair = calls
                self.assertEqual(initial.outcome, LlmCallOutcome.PARSE_ERROR.value)
                self.assertEqual(initial.finish_reason, "length")
                self.assertEqual(initial.repair_attempt, 0)
                self.assertIsNone(initial.repair_parent_call_id)

                self.assertEqual(repair.outcome, LlmCallOutcome.SUCCESS.value)
                self.assertEqual(repair.finish_reason, "stop")
                self.assertEqual(repair.repair_attempt, 1)
                self.assertEqual(repair.repair_parent_call_id, initial.id)
                self.assertEqual(repair.correlation_id, initial.correlation_id)

                # Mongo persistence never stores raw prose/prompt/content/parser errors.
                for stored in calls:
                    doc = _doc(stored)
                    self.assertTrue(_FORBIDDEN_DOC_KEYS.isdisjoint(doc.keys()))
                    for value in doc.values():
                        if isinstance(value, str):
                            self.assertNotIn(secret_sentinel, value)

                # KPI fold matches for both per-project and global.
                proj_kpi = aggregate_kpi(project_id="p1", calls=calls, loop_runs=())
                glob_kpi = aggregate_global_kpi(calls=calls, loop_runs=())
                self.assertEqual(proj_kpi.totals.length_repair_attempts, 1)
                self.assertEqual(proj_kpi.totals.length_repair_recoveries, 1)
                self.assertEqual(proj_kpi.totals.length_repair_recovery_rate, 1.0)
                self.assertEqual(proj_kpi.totals.length_repair_tokens, 100)
                self.assertEqual(proj_kpi.sites, glob_kpi.sites)
                self.assertEqual(proj_kpi.totals, glob_kpi.totals)

    def test_length_then_repair_parse_failure_across_all_five_sites(self):
        for site in _REPAIR_SITES:
            with self.subTest(site=site.value):
                audit = _audit()
                provider = ObservedProvider(
                    _ScriptedProvider(
                        ("{truncated", "length", 50, 200),
                        ("{still truncated", "length", 60, 200),
                    ),
                    call_site=site,
                )
                with llm_call_scope(audit, project_id="p1", correlation_id="corr-2"):
                    with self.assertRaises(_expected_error_for(site)):
                        asyncio.run(_invoke_site(site, provider))

                calls = sorted(audit.list_calls("p1"), key=lambda c: c.created_at)
                self.assertEqual(len(calls), 2)
                initial, repair = calls
                self.assertEqual(initial.outcome, LlmCallOutcome.PARSE_ERROR.value)
                self.assertEqual(initial.finish_reason, "length")
                self.assertEqual(initial.repair_attempt, 0)
                self.assertEqual(repair.outcome, LlmCallOutcome.PARSE_ERROR.value)
                self.assertEqual(repair.finish_reason, "length")
                self.assertEqual(repair.repair_attempt, 1)
                self.assertEqual(repair.repair_parent_call_id, initial.id)

                kpi = aggregate_kpi(project_id="p1", calls=calls, loop_runs=())
                self.assertEqual(kpi.totals.length_repair_attempts, 1)
                self.assertEqual(kpi.totals.length_repair_recoveries, 0)
                self.assertEqual(kpi.totals.length_repair_recovery_rate, 0.0)
                self.assertEqual(kpi.totals.length_repair_tokens, 260)

    def test_stop_then_repair_success_is_excluded_from_length_metrics(self):
        # Over-strict guard: normal stop->repair MUST NOT count as length repair.
        for site in _REPAIR_SITES:
            with self.subTest(site=site.value):
                audit = _audit()
                provider = ObservedProvider(
                    _ScriptedProvider(
                        ("not json", "stop", 50, 20),
                        (_valid_output_for(site), "stop", 60, 40),
                    ),
                    call_site=site,
                )
                with llm_call_scope(audit, project_id="p1", correlation_id="corr-3"):
                    asyncio.run(_invoke_site(site, provider))

                calls = sorted(audit.list_calls("p1"), key=lambda c: c.created_at)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0].finish_reason, "stop")
                self.assertEqual(calls[1].repair_parent_call_id, calls[0].id)

                kpi = aggregate_kpi(project_id="p1", calls=calls, loop_runs=())
                self.assertEqual(kpi.totals.length_repair_attempts, 0)
                self.assertEqual(kpi.totals.length_repair_recoveries, 0)
                self.assertIsNone(kpi.totals.length_repair_recovery_rate)
                self.assertEqual(kpi.totals.length_repair_tokens, 0)
                self.assertEqual(kpi.totals.length_repair_latency_ms, 0)


class RepairChainBoundariesTest(unittest.TestCase):
    def test_independent_same_site_calls_in_one_correlation_do_not_cross_link(self):
        audit = _audit()
        provider = ObservedProvider(
            _ScriptedProvider(
                (_valid_output_for(LlmCallSite.COMPARE_JUDGE), "stop", 10, 10),
                ("{cut", "length", 20, 30),
                (_valid_output_for(LlmCallSite.COMPARE_JUDGE), "stop", 25, 15),
            ),
            call_site=LlmCallSite.COMPARE_JUDGE,
        )
        with llm_call_scope(audit, project_id="p1", correlation_id="shared-job"):
            asyncio.run(_invoke_site(LlmCallSite.COMPARE_JUDGE, provider))
            asyncio.run(_invoke_site(LlmCallSite.COMPARE_JUDGE, provider))

        calls = sorted(audit.list_calls("p1"), key=lambda c: c.created_at)
        self.assertEqual(len(calls), 3)
        clean, failed_init, repaired = calls
        self.assertEqual(clean.repair_attempt, 0)
        self.assertIsNone(clean.repair_parent_call_id)
        self.assertEqual(failed_init.repair_attempt, 0)
        self.assertIsNone(failed_init.repair_parent_call_id)
        self.assertEqual(repaired.repair_attempt, 1)
        self.assertEqual(repaired.repair_parent_call_id, failed_init.id)
        self.assertNotEqual(repaired.repair_parent_call_id, clean.id)

    def test_non_repair_site_records_finish_reason_with_none_repair_attempt(self):
        audit = _audit()
        provider = ObservedProvider(
            _ScriptedProvider(
                (json.dumps({"findings": [], "checked_constraints": []}), "stop", 10, 5),
            ),
            call_site=LlmCallSite.WRITING_GATE,
        )
        gate = WritingGateService(provider, prompt_templates=_templates())
        req = WritingRequest(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            instruction="이어 써줘",
            draft_excerpt="민아는 서 있었다.",
        )
        cand = WritingCandidate(
            request_id="req-1",
            project_id="p1",
            task_type=WritingTaskType.CONTINUE_SCENE,
            output_type=WritingOutputType.DRAFT_PATCH,
            text="민아는 걸어갔다.",
        )
        from services.application.app.context_search.models import ContextPackage
        pkg = ContextPackage(
            project_id="p1",
            purpose=ContextSearchPurpose.WRITING_CONTEXT,
            macro_items=(),
            micro_evidence=(),
            constraints=(),
            do_not_use=(),
            token_estimate_total=0,
            degraded=False,
        )
        with llm_call_scope(audit, project_id="p1", correlation_id="req-1"):
            asyncio.run(gate.evaluate(request=req, candidate=cand, package=pkg))

        [call] = audit.list_calls("p1")
        self.assertEqual(call.finish_reason, "stop")
        self.assertIsNone(call.repair_attempt)
        self.assertIsNone(call.repair_parent_call_id)

    def test_provider_error_on_repair_keeps_finish_reason_none_and_tokens_none(self):
        audit = _audit()
        provider = ObservedProvider(
            _ScriptedProvider(
                ("{cut", "length", 50, 100),
                ProviderError(
                    code=ProviderErrorCode.TIMEOUT, message="timeout", retryable=True
                ),
            ),
            call_site=LlmCallSite.COMPARE_JUDGE,
        )
        with llm_call_scope(audit, project_id="p1", correlation_id="corr-err"):
            with self.assertRaises(ProviderError):
                asyncio.run(_invoke_site(LlmCallSite.COMPARE_JUDGE, provider))

        calls = sorted(audit.list_calls("p1"), key=lambda c: c.created_at)
        self.assertEqual(len(calls), 2)
        initial, repair = calls
        self.assertEqual(repair.outcome, LlmCallOutcome.PROVIDER_ERROR.value)
        self.assertIsNone(repair.finish_reason)
        self.assertEqual(repair.repair_attempt, 1)
        self.assertEqual(repair.repair_parent_call_id, initial.id)

        kpi = aggregate_kpi(project_id="p1", calls=calls, loop_runs=())
        self.assertEqual(kpi.totals.length_repair_attempts, 1)
        self.assertEqual(kpi.totals.length_repair_recoveries, 0)
        self.assertEqual(kpi.totals.length_repair_recovery_rate, 0.0)
        # Provider never reported token usage for the failed repair -> None, not 0.
        self.assertIsNone(kpi.totals.length_repair_tokens)

    def test_unknown_parent_finish_reason_is_never_counted_as_length(self):
        # Over-strict guard: legacy/unknown finish_reason=None must NOT be treated as length.
        now = datetime(2026, 12, 8, tzinfo=UTC)
        calls = [
            StoredLlmCall(
                id="llmc:1", project_id="p1", call_site="analysis_extractor",
                correlation_id="c1", model="m", outcome="parse_error",
                decision=None, gate_quality_score=None, total_tokens=100,
                latency_ms=50, error_type="AnalysisExtractionError",
                created_at=now, finish_reason=None, repair_attempt=0,
                repair_parent_call_id=None,
            ),
            StoredLlmCall(
                id="llmc:2", project_id="p1", call_site="analysis_extractor",
                correlation_id="c1", model="m", outcome="success",
                decision=None, gate_quality_score=None, total_tokens=80,
                latency_ms=40, error_type=None, created_at=now,
                finish_reason="stop", repair_attempt=1,
                repair_parent_call_id="llmc:1",
            ),
        ]
        kpi = aggregate_kpi(project_id="p1", calls=calls, loop_runs=())
        self.assertEqual(kpi.totals.length_repair_attempts, 0)
        self.assertEqual(kpi.totals.length_repair_recoveries, 0)
        self.assertIsNone(kpi.totals.length_repair_recovery_rate)
        self.assertEqual(kpi.totals.length_repair_tokens, 0)


if __name__ == "__main__":
    unittest.main()
