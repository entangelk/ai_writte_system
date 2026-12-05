import json
import unittest

from services.application.app.analysis.extractor import (
    AnalysisCandidateDraft,
    AnalysisExtractionAdapter,
    AnalysisExtractionError,
)
from services.application.app.analysis.models import (
    AnalysisCandidateType,
    AnalysisJobFailureReason,
    AnalysisJobStatus,
    AnalysisProvenance,
    CandidateSourceAnchor,
)
from services.application.app.analysis.repository import (
    DuplicateAnalysisCandidateRequest,
)
from services.application.app.analysis.runner import AnalysisExtractionRunner
from services.application.app.analysis.runner import AnalysisRunnerConfigurationError
from services.application.app.analysis.service import (
    AnalysisService,
    InMemoryAnalysisRepository,
    InvalidAnalysisCandidate,
    InvalidCandidateSource,
)
from services.application.app.analysis.source import CoreSotSourceAdapter
from services.application.app.core_sot.models import SourceRef
from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
    NotFound,
)
from services.llm_gateway.app.errors import ProviderError, ProviderErrorCode
from services.llm_gateway.app.provider import FakeLLMProvider, GenerationResult


class AnalysisExtractionRunnerTest(unittest.IsolatedAsyncioTestCase):
    def test_runner_requires_source_validating_analysis_service(self):
        saved = self._saved_source()

        with self.assertRaises(AnalysisRunnerConfigurationError):
            AnalysisExtractionRunner(
                analysis_service=AnalysisService(InMemoryAnalysisRepository()),
                snapshot_loader=CoreSotSourceAdapter(saved["core_sot"]),
                extractor=_StaticExtractor(()),
            )

    async def test_runner_loads_extracts_validates_and_stores_candidates(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        provider = FakeLLMProvider(
            [
                self._provider_result(
                    [
                        self._candidate(
                            "character_observation",
                            {"name": "민아", "observation": "민아가 편지를 발견했다."},
                            0,
                        ),
                        self._candidate(
                            "event_observation",
                            {"event": "민아가 편지를 발견했다."},
                            1,
                        ),
                    ]
                )
            ]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=AnalysisExtractionAdapter(provider, source_refs=saved["refs"]),
        )

        result = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertFalse(result.job_idempotent_replay)
        self.assertEqual(len(result.candidates), 2)
        self.assertEqual(result.candidate_idempotent_replays, (False, False))
        self.assertEqual(len(analysis_repo.jobs), 1)
        self.assertEqual(len(analysis_repo.tasks), 2)
        self.assertEqual(len(analysis_repo.candidates), 2)
        self.assertEqual(
            {candidate.candidate_type for candidate in result.candidates},
            {
                AnalysisCandidateType.CHARACTER_OBSERVATION,
                AnalysisCandidateType.EVENT_OBSERVATION,
            },
        )
        request_payload = json.loads(provider.requests[0].messages[-1].content)
        self.assertEqual(request_payload["snapshot_raw_text"], saved["raw_text"])
        self.assertNotIn(saved["refs"][0].id, provider.requests[0].messages[-1].content)

    async def test_runner_replays_same_job_tasks_and_candidates(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        payload = self._content(
            [
                self._candidate(
                    "character_observation",
                    {"name": "민아", "observation": "민아가 편지를 발견했다."},
                    0,
                )
            ]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=AnalysisExtractionAdapter(
                source_refs=saved["refs"],
                provider=FakeLLMProvider(
                    [
                        GenerationResult(model="fake-gemma", content=payload, finish_reason="stop"),
                        GenerationResult(model="fake-gemma", content=payload, finish_reason="stop"),
                    ]
                )
            ),
        )

        first = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )
        replay = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertFalse(first.job_idempotent_replay)
        self.assertTrue(replay.job_idempotent_replay)
        self.assertEqual(replay.candidate_idempotent_replays, (True,))
        self.assertEqual(replay.job.id, first.job.id)
        self.assertEqual(replay.candidates[0].id, first.candidates[0].id)
        self.assertEqual(len(analysis_repo.jobs), 1)
        self.assertEqual(len(analysis_repo.tasks), 1)
        self.assertEqual(len(analysis_repo.candidates), 1)

    async def test_runner_dedupes_duplicate_logical_key_in_same_run_result(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        draft = self._draft(
            logical_key="character:min-a",
            source_anchor=saved["anchors"]["min-a"],
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=_StaticExtractor((draft, draft)),
        )

        result = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidate_idempotent_replays, (False,))
        self.assertEqual(len(analysis_repo.candidates), 1)

    async def test_runner_preflights_all_drafts_before_candidate_writes(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        # 스키마 중복 전수조사 A 이후 모델은 quote를 못 틀린다(서버가 카탈로그에서
        # 조립). 남은 실패 축은 "추출 카탈로그에는 있지만 러너의 정본 카탈로그에는
        # 없는 id"다 — 조립은 되고 서비스 검증에서 거부된다.
        ghost_ref = SourceRef(
            id="ghost-ref",
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            block_id="block-9",
            start_offset=0,
            end_offset=2,
            quote="잘못된 인용",
            content_hash=saved["anchors"]["letter"]["content_hash"],
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=AnalysisExtractionAdapter(
                source_refs=(*saved["refs"], ghost_ref),
                provider=FakeLLMProvider(
                    [
                        self._provider_result(
                            [
                                self._candidate(
                                    "character_observation",
                                    {
                                        "name": "민아",
                                        "observation": "민아가 편지를 발견했다.",
                                    },
                                    0,
                                ),
                                self._candidate(
                                    "event_observation",
                                    {"event": "민아가 편지를 발견했다."},
                                    2,
                                ),
                            ]
                        )
                    ]
                )
            ),
        )

        with self.assertRaises(InvalidAnalysisCandidate):
            await runner.run(
                project_id=saved["project_id"],
                snapshot_id=saved["snapshot_id"],
                idempotency_key="analysis-run-1",
            )

        self.assertEqual(len(analysis_repo.candidates), 0)

    async def test_runner_preflights_logical_key_before_candidate_writes(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=_StaticExtractor(
                (
                    self._draft(
                        logical_key="character:min-a",
                        source_anchor=saved["anchors"]["min-a"],
                    ),
                    self._draft(
                        logical_key="",
                        source_anchor=saved["anchors"]["min-a"],
                    ),
                )
            ),
        )

        with self.assertRaises(InvalidAnalysisCandidate):
            await runner.run(
                project_id=saved["project_id"],
                snapshot_id=saved["snapshot_id"],
                idempotency_key="analysis-run-1",
            )

        self.assertEqual(len(analysis_repo.candidates), 0)

    async def test_runner_marks_job_succeeded_on_success(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=_StaticExtractor(
                (
                    self._draft(
                        logical_key="character:min-a",
                        source_anchor=saved["anchors"]["min-a"],
                    ),
                )
            ),
        )

        result = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertEqual(result.job.status, AnalysisJobStatus.SUCCEEDED)
        self.assertIsNone(result.job.failure_reason)
        self.assertEqual(
            analysis_repo.get_job(result.job.id).status,
            AnalysisJobStatus.SUCCEEDED,
        )

    async def test_runner_replay_does_not_reexecute_extraction(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        extractor = _CountingExtractor(
            (
                self._draft(
                    logical_key="character:min-a",
                    source_anchor=saved["anchors"]["min-a"],
                ),
            )
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        first = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )
        replay = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertEqual(extractor.calls, 1)  # replay must not re-extract
        self.assertTrue(replay.job_idempotent_replay)
        self.assertEqual(replay.job.status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(replay.candidate_idempotent_replays, (True,))
        self.assertEqual(replay.candidates[0].id, first.candidates[0].id)
        self.assertEqual(len(analysis_repo.candidates), 1)

    async def test_runner_marks_failed_snapshot_not_found(self):
        await self._assert_failed_reason(
            extractor=_StaticExtractor(()),
            snapshot_id="missing-snapshot",
            expected=AnalysisJobFailureReason.SNAPSHOT_NOT_FOUND,
            expected_exc=NotFound,
        )

    async def test_runner_marks_failed_schema_invalid_on_malformed_provider(self):
        await self._assert_failed_reason(
            extractor=AnalysisExtractionAdapter(
                provider=FakeLLMProvider(
                    [
                        GenerationResult(
                            model="fake-gemma",
                            content="not json",
                            finish_reason="stop",
                        )
                    ]
                )
            ),
            expected=AnalysisJobFailureReason.SCHEMA_INVALID,
            expected_exc=AnalysisExtractionError,
        )

    async def test_runner_provider_error_propagates_unwrapped_as_provider_error(self):
        # Tracked debt #8 reinforcement (2026-07-08 audit issue #3): drive the
        # REAL extraction adapter with a provider that raises a Gateway
        # ProviderError. The extractor must NOT wrap it (that would misclassify
        # it as schema_invalid → 400); it propagates unwrapped, the runner maps
        # the failure to provider_error, and re-raises the original ProviderError
        # (which the /run endpoint then maps to 502). Closes the extractor→runner
        # link that the endpoint stub tests could not exercise.
        await self._assert_failed_reason(
            extractor=AnalysisExtractionAdapter(_ProviderErrorProvider()),
            expected=AnalysisJobFailureReason.PROVIDER_ERROR,
            expected_exc=ProviderError,
        )

    async def test_runner_marks_failed_schema_invalid_on_base_validation(self):
        # Empty logical_key raises plain InvalidAnalysisCandidate (not source,
        # not extraction): locks the base -> schema_invalid mapping branch.
        saved = self._saved_source()
        await self._assert_failed_reason(
            saved=saved,
            extractor=_StaticExtractor(
                (
                    self._draft(
                        logical_key="",
                        source_anchor=saved["anchors"]["min-a"],
                    ),
                )
            ),
            expected=AnalysisJobFailureReason.SCHEMA_INVALID,
            expected_exc=InvalidAnalysisCandidate,
        )

    async def test_runner_marks_failed_source_invalid_on_anchor_mismatch(self):
        saved = self._saved_source()
        bad_anchor = {**saved["anchors"]["min-a"], "quote": "잘못된 인용"}
        await self._assert_failed_reason(
            saved=saved,
            extractor=_StaticExtractor(
                (self._draft(logical_key="character:min-a", source_anchor=bad_anchor),)
            ),
            expected=AnalysisJobFailureReason.SOURCE_INVALID,
            expected_exc=InvalidCandidateSource,
        )

    async def test_runner_marks_failed_provider_error_on_extract_exception(self):
        await self._assert_failed_reason(
            extractor=_RaisingExtractor(RuntimeError("gateway down")),
            expected=AnalysisJobFailureReason.PROVIDER_ERROR,
            expected_exc=RuntimeError,
        )

    async def test_runner_marks_failed_duplicate_conflict_on_storage_duplicate(self):
        saved = self._saved_source()
        repo = _DuplicateOnWriteRepo()
        source_adapter = CoreSotSourceAdapter(saved["core_sot"])
        analysis_service = AnalysisService(repo, source_ref_resolver=source_adapter)
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=_StaticExtractor(
                (
                    self._draft(
                        logical_key="character:min-a",
                        source_anchor=saved["anchors"]["min-a"],
                    ),
                )
            ),
        )

        with self.assertRaises(DuplicateAnalysisCandidateRequest):
            await runner.run(
                project_id=saved["project_id"],
                snapshot_id=saved["snapshot_id"],
                idempotency_key="analysis-run-1",
            )

        job = next(iter(repo.jobs.values()))
        self.assertEqual(job.status, AnalysisJobStatus.FAILED)
        self.assertEqual(
            job.failure_reason, AnalysisJobFailureReason.DUPLICATE_CONFLICT
        )
        self.assertEqual(len(repo.candidates), 0)

    async def _assert_failed_reason(
        self,
        *,
        extractor,
        expected,
        saved=None,
        snapshot_id=None,
        expected_exc=Exception,
    ):
        saved = saved or self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        with self.assertRaises(expected_exc) as raised:
            await runner.run(
                project_id=saved["project_id"],
                snapshot_id=snapshot_id or saved["snapshot_id"],
                idempotency_key="analysis-run-1",
            )

        job = next(iter(analysis_repo.jobs.values()))
        self.assertEqual(job.status, AnalysisJobStatus.FAILED)
        self.assertEqual(job.failure_reason, expected)
        # failure_detail is the stringified original exception (re-raised as-is).
        self.assertEqual(job.failure_detail, str(raised.exception))
        self.assertEqual(len(analysis_repo.candidates), 0)

    async def test_runner_replay_of_failed_job_does_not_reexecute(self):
        # Existing-job replay is state-agnostic: a failed job is returned as-is
        # and never re-run.
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        bad_anchor = {**saved["anchors"]["min-a"], "quote": "잘못된 인용"}
        extractor = _CountingExtractor(
            (self._draft(logical_key="character:min-a", source_anchor=bad_anchor),)
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        with self.assertRaises(InvalidCandidateSource):
            await runner.run(
                project_id=saved["project_id"],
                snapshot_id=saved["snapshot_id"],
                idempotency_key="analysis-run-1",
            )

        replay = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertEqual(extractor.calls, 1)  # failed job is not re-extracted
        self.assertTrue(replay.job_idempotent_replay)
        self.assertEqual(replay.job.status, AnalysisJobStatus.FAILED)
        self.assertEqual(
            replay.job.failure_reason, AnalysisJobFailureReason.SOURCE_INVALID
        )
        self.assertEqual(replay.candidates, ())

    async def test_runner_replay_of_non_terminal_job_does_not_reexecute(self):
        # A pre-existing pending/running job is also replayed without re-running.
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        analysis_service.create_job(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )  # pending job exists before the runner is invoked
        extractor = _CountingExtractor(
            (
                self._draft(
                    logical_key="character:min-a",
                    source_anchor=saved["anchors"]["min-a"],
                ),
            )
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        result = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        )

        self.assertEqual(extractor.calls, 0)  # never extracted
        self.assertTrue(result.job_idempotent_replay)
        self.assertEqual(result.job.status, AnalysisJobStatus.PENDING)
        self.assertEqual(result.candidates, ())

    async def test_runner_succeeds_with_empty_extraction_result(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=_StaticExtractor(()),
        )

        result = await runner.run(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-empty",
        )

        self.assertEqual(result.job.status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(result.candidates, ())
        self.assertEqual(result.candidate_idempotent_replays, ())
        self.assertEqual(len(analysis_repo.candidates), 0)

    async def test_runner_run_job_executes_existing_pending_job(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        job = analysis_service.create_job(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        ).job
        extractor = _CountingExtractor(
            (
                self._draft(
                    logical_key="character:min-a",
                    source_anchor=saved["anchors"]["min-a"],
                ),
            )
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        result = await runner.run_job(project_id=saved["project_id"], job_id=job.id)

        self.assertEqual(extractor.calls, 1)
        self.assertFalse(result.job_idempotent_replay)
        self.assertEqual(result.job.id, job.id)
        self.assertEqual(result.job.status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(len(analysis_repo.candidates), 1)

    async def test_runner_run_job_replays_existing_non_pending_job(self):
        saved = self._saved_source()
        analysis_service, analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        job = analysis_service.create_job(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-run-1",
        ).job
        analysis_service.mark_job_running(project_id=saved["project_id"], job_id=job.id)
        succeeded = analysis_service.mark_job_succeeded(
            project_id=saved["project_id"],
            job_id=job.id,
        )
        extractor = _CountingExtractor(
            (
                self._draft(
                    logical_key="character:min-a",
                    source_anchor=saved["anchors"]["min-a"],
                ),
            )
        )
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )

        result = await runner.run_job(project_id=saved["project_id"], job_id=job.id)

        self.assertEqual(extractor.calls, 0)
        self.assertTrue(result.job_idempotent_replay)
        self.assertEqual(result.job.id, succeeded.id)
        self.assertEqual(result.job.status, AnalysisJobStatus.SUCCEEDED)
        self.assertEqual(result.candidates, ())
        self.assertEqual(len(analysis_repo.candidates), 0)

    async def test_runner_attaches_writing_candidate_report_to_extract_snapshot(self):
        # v1.6.71 보강 (B2): a pending job's immutable advisory report is attached
        # to the snapshot the extractor receives, so analysis consumes it as an
        # advisory extract input. Removing the runner attach re-fails this test.
        saved = self._saved_source()
        analysis_service, _analysis_repo, source_adapter = self._analysis(
            saved["core_sot"]
        )
        report = {"candidate_claims": [
            {"type": "narrative_event", "text": "문이 열렸다"}]}
        job = analysis_service.create_job(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-report-attach",
            writing_candidate_report=report,
        ).job
        extractor = _RecordingExtractor(())
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )
        await runner.run_job(project_id=saved["project_id"], job_id=job.id)
        self.assertIsNotNone(extractor.last_snapshot)
        self.assertEqual(
            extractor.last_snapshot.writing_candidate_report, report)

    async def test_runner_attaches_known_character_names_for_the_project(self):
        """v9 (2026-12-05): 이름 공급자가 있으면 그 프로젝트의 이름이 추출
        스냅숏에 실린다. under-strict: 부착을 지우면 빈 튜플이 되어 실패한다.
        over-strict: 다른 project_id 로 묻으면 공급자 단정이 실패한다."""
        saved = self._saved_source()
        analysis_service, _repo, source_adapter = self._analysis(saved["core_sot"])
        asked = []

        class _Names:
            def list_known_character_names(self, project_id):
                asked.append(project_id)
                return ("인물A", "인물B")

        extractor = _RecordingExtractor(())
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
            known_character_names=_Names(),
        )
        await runner.run(project_id=saved["project_id"],
                         snapshot_id=saved["snapshot_id"],
                         idempotency_key="analysis-known-names")
        self.assertEqual(asked, [saved["project_id"]])
        self.assertEqual(extractor.last_snapshot.known_character_names,
                         ("인물A", "인물B"))

    def _question_draft(self, key, anchor, payload, resolves=None):
        return AnalysisCandidateDraft(
            candidate_type=AnalysisCandidateType.OPEN_QUESTION_OBSERVATION,
            provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=0.9,
            source_anchors=(CandidateSourceAnchor(**anchor),),
            payload=payload,
            logical_key=key,
            resolves_candidate_id=resolves,
        )

    def _judging(self, repo):
        from services.application.app.analysis.identity_groups import (
            CandidateIdentityGroupService,
            InMemoryCandidateIdentityGroupRepository,
        )
        from services.application.app.analysis.identity_judging import (
            CandidateIdentityJudgingService,
        )

        groups = CandidateIdentityGroupService(InMemoryCandidateIdentityGroupRepository())
        return groups, CandidateIdentityJudgingService(
            group_service=groups, candidate_repository=repo)

    async def test_runner_offers_open_questions_and_links_the_answer(self):
        """v10 (2026-12-05): 앞 회차의 떡밥을 추출 스냅숏에 싣고, 이 회차의
        후보가 그 답이면(resolves) 기록 뒤 같은 그룹으로 잇는다.
        under-strict: 부착을 지우면 open_questions 단정이, 연결을 지우면
        그룹 단정이 실패한다."""
        saved = self._saved_source()
        analysis_service, repo, source_adapter = self._analysis(saved["core_sot"])
        anchor = saved["anchors"]["letter"]
        first = await AnalysisExtractionRunner(
            analysis_service=analysis_service, snapshot_loader=source_adapter,
            extractor=_StaticExtractor((self._question_draft(
                "q-1", anchor, {"question": "편지는 누가 보냈나?"}),)),
        ).run(project_id=saved["project_id"], snapshot_id=saved["snapshot_id"],
              idempotency_key="ep-1")
        (question,) = first.candidates
        groups, judging = self._judging(repo)

        class _Open:
            def list_open_questions(self, project_id):
                return ((question.id, "편지는 누가 보냈나?"),)

        extractor = _RecordingExtractor((self._question_draft(
            "a-1", anchor,
            {"question": "편지는 누가 보냈나?", "answer": "민아의 언니"},
            resolves=question.id),))
        second = await AnalysisExtractionRunner(
            analysis_service=analysis_service, snapshot_loader=source_adapter,
            extractor=extractor, identity_judging=judging, open_questions=_Open(),
        ).run(project_id=saved["project_id"], snapshot_id=saved["snapshot_id"],
              idempotency_key="ep-2")

        self.assertEqual(extractor.last_snapshot.open_questions,
                         ((question.id, "편지는 누가 보냈나?"),))
        (answer,) = second.candidates
        (group,) = groups.list_groups(saved["project_id"])
        self.assertEqual(
            {m.candidate_id for m in groups.list_members(saved["project_id"], group.group_id)},
            {question.id, answer.id})

    async def test_runner_without_a_names_provider_sends_no_names(self):
        saved = self._saved_source()
        analysis_service, _repo, source_adapter = self._analysis(saved["core_sot"])
        extractor = _RecordingExtractor(())
        runner = AnalysisExtractionRunner(
            analysis_service=analysis_service,
            snapshot_loader=source_adapter,
            extractor=extractor,
        )
        await runner.run(project_id=saved["project_id"],
                         snapshot_id=saved["snapshot_id"],
                         idempotency_key="analysis-no-names")
        self.assertEqual(extractor.last_snapshot.known_character_names, ())

    def test_create_job_preserves_writing_candidate_report(self):
        # v1.6.71 보강 (B2): the advisory report survives a create→get round-trip
        # (immutable_payload wrapping) so a replayed job reuses the same copy.
        saved = self._saved_source()
        analysis_service, _repo, _adapter = self._analysis(saved["core_sot"])
        report = {"risk_notes": [{"type": "pov", "severity": "high"}]}
        job = analysis_service.create_job(
            project_id=saved["project_id"],
            snapshot_id=saved["snapshot_id"],
            idempotency_key="analysis-report-rt",
            writing_candidate_report=report,
        ).job
        fetched = analysis_service.get_job(
            project_id=saved["project_id"], job_id=job.id)
        self.assertEqual(fetched.writing_candidate_report, report)

    def _analysis(self, core_sot):
        repo = InMemoryAnalysisRepository()
        source_adapter = CoreSotSourceAdapter(core_sot)
        return (
            AnalysisService(repo, source_ref_resolver=source_adapter),
            repo,
            source_adapter,
        )

    def _saved_source(self):
        core_sot = CoreSotService(InMemoryCoreSotRepository())
        project = core_sot.create_project(name="Novel")
        draft = core_sot.create_draft(project_id=project.id, title="Episode 1")
        raw_text = "민아는 파란 편지를 발견했다.\n\n다음 장면."
        saved = core_sot.save_draft(
            project_id=project.id,
            draft_id=draft.id,
            raw_text=raw_text,
            idempotency_key="save-1",
        )
        min_a = self._source_ref(core_sot, project.id, saved.snapshot.id, raw_text, "민아")
        letter = self._source_ref(
            core_sot, project.id, saved.snapshot.id, raw_text, "편지"
        )
        return {
            "core_sot": core_sot,
            "project_id": project.id,
            "snapshot_id": saved.snapshot.id,
            "raw_text": raw_text,
            "refs": (min_a, letter),
            "anchors": {
                "min-a": self._anchor(min_a),
                "letter": self._anchor(letter),
            },
        }

    @staticmethod
    def _source_ref(core_sot, project_id, snapshot_id, raw_text, quote):
        start = raw_text.index(quote)
        return core_sot.create_source_ref(
            project_id=project_id,
            snapshot_id=snapshot_id,
            start_offset=start,
            end_offset=start + len(quote),
        )

    @staticmethod
    def _anchor(source_ref):
        return {
            "source_ref_id": source_ref.id,
            "start_offset": source_ref.start_offset,
            "end_offset": source_ref.end_offset,
            "quote": source_ref.quote,
            "content_hash": source_ref.content_hash,
        }

    @staticmethod
    def _candidate(candidate_type, payload, source_ref_index):
        # v7: provider output contains only the request-local catalog index.
        return {
            "candidate_type": candidate_type,
            "provenance": "source_observed",
            "confidence": 0.9,
            "source_anchors": [
                {"source_ref_index": source_ref_index}
            ],
            "payload": payload,
        }

    @staticmethod
    def _draft(logical_key, source_anchor):
        return AnalysisCandidateDraft(
            candidate_type=AnalysisCandidateType.CHARACTER_OBSERVATION,
            provenance=AnalysisProvenance.SOURCE_OBSERVED,
            confidence=0.9,
            source_anchors=(CandidateSourceAnchor(**source_anchor),),
            payload={"name": "민아", "observation": "민아가 편지를 발견했다."},
            logical_key=logical_key,
        )

    def _provider_result(self, candidates):
        return GenerationResult(
            model="fake-gemma",
            content=self._content(candidates),
            finish_reason="stop",
        )

    @staticmethod
    def _content(candidates):
        return json.dumps({"candidates": candidates}, ensure_ascii=False)

class _StaticExtractor:
    def __init__(self, drafts):
        self._drafts = drafts

    async def extract(self, _snapshot):
        return self._drafts


class _CountingExtractor:
    def __init__(self, drafts):
        self._drafts = drafts
        self.calls = 0

    async def extract(self, _snapshot):
        self.calls += 1
        return self._drafts


class _RaisingExtractor:
    def __init__(self, error):
        self._error = error

    async def extract(self, _snapshot):
        raise self._error


class _RecordingExtractor:
    # Captures the snapshot the runner passes to extract, so a test can assert
    # the runner attached the advisory writing_candidate_report (v1.6.71 보강 B2).
    def __init__(self, drafts):
        self._drafts = drafts
        self.last_snapshot = None

    async def extract(self, snapshot):
        self.last_snapshot = snapshot
        return self._drafts


class _ProviderErrorProvider:
    """LLM provider whose generate() raises a real Gateway ProviderError.

    Fed into the REAL extraction adapter so the extractor→runner chain is
    exercised end-to-end (the extractor must NOT wrap the ProviderError into an
    AnalysisExtractionError, which would misclassify it as schema_invalid/400).
    """

    async def generate(self, request):
        raise ProviderError(
            code=ProviderErrorCode.UNAVAILABLE,
            message="gateway is unavailable",
            retryable=True,
            provider="llm_gateway",
        )


class _DuplicateOnWriteRepo(InMemoryAnalysisRepository):
    def put_candidates(self, candidates):
        raise DuplicateAnalysisCandidateRequest("duplicate candidate request")


if __name__ == "__main__":
    unittest.main()
