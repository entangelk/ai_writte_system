"""Prompt assembly tests for Phase 2A provider wiring."""

import json
import unittest

from services.application.app.analysis.models import SnapshotText
from services.application.app.analysis.prompt_builder import (
    AnalysisPromptBuildError,
    build_analysis_extract_request,
)
from services.application.app.analysis.prompt_templates import (
    ANALYSIS_EXTRACT_TASK_TYPE,
    PromptTemplateService,
    InMemoryPromptTemplateRepository,
)
from services.application.app.core_sot.models import SourceRef


class AnalysisPromptBuilderTest(unittest.TestCase):
    def test_build_request_contains_template_snapshot_and_source_ref_catalog(self):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="민아는 파란 편지를 발견했다.",
            content_hash="hash-1",
            block_ids=("block-1",),
        )
        source_ref = SourceRef(
            id="source-ref-1",
            project_id="project-1",
            snapshot_id="snapshot-1",
            block_id="block-1",
            start_offset=0,
            end_offset=2,
            quote="민아",
            content_hash="hash-1",
        )

        request = build_analysis_extract_request(
            snapshot=snapshot,
            source_refs=(source_ref,),
            prompt_template=template,
            model="gemma",
            max_tokens=512,
        )

        self.assertEqual(request.model, "gemma")
        self.assertEqual(request.max_tokens, 512)
        self.assertFalse(request.thinking)
        self.assertEqual(request.messages[0].role, "system")
        self.assertEqual(request.messages[0].content, template.template)
        payload = json.loads(request.messages[1].content)
        self.assertEqual(payload["task_type"], ANALYSIS_EXTRACT_TASK_TYPE)
        self.assertEqual(payload["prompt_version"], template.version)
        self.assertEqual(payload["snapshot"]["raw_text"], snapshot.raw_text)
        # v7: 실제 source_ref/block id는 서버에만 남고 모델은 요청 로컬 순번과
        # 인용문만 본다.
        self.assertEqual(
            payload["source_ref_catalog"],
            [
                {
                    "source_ref_index": 0,
                    "quote": "민아",
                }
            ],
        )
        self.assertEqual(payload["snapshot"], {"raw_text": snapshot.raw_text})
        self.assertNotIn("source-ref-1", request.messages[1].content)
        self.assertNotIn("block-1", request.messages[1].content)
        self.assertNotIn("project-1", request.messages[1].content)
        self.assertNotIn("snapshot-1", request.messages[1].content)
        self.assertEqual(payload["output_contract"]["top_level_key"], "candidates")

    def test_build_request_includes_writing_candidate_report_when_present(self):
        # v1.6.71 보강 (B2): when the runner attaches an advisory report, the
        # extract prompt surfaces it so analysis consumes the report as an
        # advisory input. Removing the inclusion re-fails this test.
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        report = {"risk_notes": [
            {"type": "pov", "severity": "high", "message": "시점"}]}
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="민아는 파란 편지를 발견했다.",
            content_hash="hash-1",
            block_ids=("block-1",),
            writing_candidate_report=report,
        )
        source_ref = SourceRef(
            id="source-ref-1",
            project_id="project-1",
            snapshot_id="snapshot-1",
            block_id="block-1",
            start_offset=0,
            end_offset=2,
            quote="민아",
            content_hash="hash-1",
        )
        request = build_analysis_extract_request(
            snapshot=snapshot,
            source_refs=(source_ref,),
            prompt_template=template,
        )
        payload = json.loads(request.messages[1].content)
        self.assertEqual(payload["writing_candidate_report"], report)

    def _names_request(self, names):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v9()
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="나는 파란 편지를 발견했다.",
            content_hash="hash-1",
            block_ids=("block-1",),
            known_character_names=names,
        )
        source_ref = SourceRef(
            id="source-ref-1", project_id="project-1", snapshot_id="snapshot-1",
            block_id="block-1", start_offset=0, end_offset=1, quote="나",
            content_hash="hash-1",
        )
        return build_analysis_extract_request(
            snapshot=snapshot, source_refs=(source_ref,), prompt_template=template,
        )

    def test_known_character_names_ride_before_the_catalog(self):
        """v9 (2026-12-05): 프로젝트가 이미 쓰는 인물 이름을 넘긴다. 순서는
        보존하고(빈도순은 공급자가 정한다), 권위 카탈로그는 여전히 마지막이다
        (소형 모델이 마지막 네임스페이스를 과신한다 — 위 builder 주석)."""
        request = self._names_request(("인물A", "인물B"))
        payload = json.loads(request.messages[1].content)
        self.assertEqual(payload["known_character_names"], ["인물A", "인물B"])
        keys = list(payload)
        self.assertLess(keys.index("known_character_names"),
                        keys.index("source_ref_catalog"))

    def test_no_known_names_leaves_the_payload_unchanged(self):
        """over-strict 방향: 이름이 없으면 키 자체가 없다 — 첫 회차와 이름
        공급자가 없는 조립(스모크·테스트)의 요청이 종전과 같다."""
        payload = json.loads(self._names_request(()).messages[1].content)
        self.assertNotIn("known_character_names", payload)

    def test_v7_strips_report_pointers_and_server_source_ids(self):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        report = {
            "candidate_claims": [
                {
                    "text": "문이 열렸다.",
                    "related_context_pointers": [
                        {
                            "collection": "source_blocks",
                            "document_id": "old-snapshot:block:4",
                            "version_id": "old-version",
                            "content_hash": "old-hash",
                        }
                    ],
                }
            ]
        }
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="new-snapshot",
            raw_text="문이 열렸다.",
            content_hash="new-hash",
            block_ids=("new-block",),
            writing_candidate_report=report,
        )
        source_ref = SourceRef(
            id="current-source-ref",
            project_id="project-1",
            snapshot_id="new-snapshot",
            block_id="new-block",
            start_offset=0,
            end_offset=8,
            quote="문이 열렸다.",
            content_hash="new-hash",
        )

        request = build_analysis_extract_request(
            snapshot=snapshot,
            source_refs=(source_ref,),
            prompt_template=template,
        )
        payload = json.loads(request.messages[1].content)

        self.assertEqual(
            payload["writing_candidate_report"],
            {"candidate_claims": [{"text": "문이 열렸다."}]},
        )
        self.assertEqual(
            payload["source_ref_catalog"][0],
            {"source_ref_index": 0, "quote": "문이 열렸다."},
        )
        system = request.messages[0].content
        self.assertIn("advisory provenance", system)
        self.assertIn("server-owned", system)
        raw_payload = request.messages[1].content
        for server_identifier in (
            "current-source-ref", "old-snapshot:block:4", "old-version",
            "old-hash", "new-snapshot", "new-block", "new-hash", "project-1",
        ):
            self.assertNotIn(server_identifier, raw_payload)
        self.assertLess(
            raw_payload.index("writing_candidate_report"),
            raw_payload.index("source_ref_catalog"),
        )

    def test_build_request_omits_writing_candidate_report_when_absent(self):
        # over-strict guard: a snapshot without a report yields null, not a
        # KeyError — analysis runs normally for legacy accepts that carry no
        # candidate report.
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="민아는 파란 편지를 발견했다.",
            content_hash="hash-1",
            block_ids=("block-1",),
        )
        source_ref = SourceRef(
            id="source-ref-1",
            project_id="project-1",
            snapshot_id="snapshot-1",
            block_id="block-1",
            start_offset=0,
            end_offset=2,
            quote="민아",
            content_hash="hash-1",
        )
        request = build_analysis_extract_request(
            snapshot=snapshot,
            source_refs=(source_ref,),
            prompt_template=template,
        )
        payload = json.loads(request.messages[1].content)
        self.assertIsNone(payload["writing_candidate_report"])

    def test_empty_source_ref_catalog_is_explicit_error(self):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="text",
            content_hash="hash-1",
            block_ids=("block-1",),
        )

        with self.assertRaises(AnalysisPromptBuildError):
            build_analysis_extract_request(
                snapshot=snapshot,
                source_refs=(),
                prompt_template=template,
            )

    def test_cross_snapshot_source_ref_is_rejected_before_provider_call(self):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()
        ).seed_analysis_extract_v7()
        snapshot = SnapshotText(
            project_id="project-1",
            snapshot_id="snapshot-1",
            raw_text="text",
            content_hash="hash-1",
            block_ids=("block-1",),
        )
        source_ref = SourceRef(
            id="source-ref-1",
            project_id="project-1",
            snapshot_id="snapshot-2",
            block_id="block-1",
            start_offset=0,
            end_offset=4,
            quote="text",
            content_hash="hash-1",
        )

        with self.assertRaises(AnalysisPromptBuildError):
            build_analysis_extract_request(
                snapshot=snapshot,
                source_refs=(source_ref,),
                prompt_template=template,
            )


if __name__ == "__main__":
    unittest.main()
