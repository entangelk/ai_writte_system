"""떡밥 길이(horizon)와 회수(answer) — 추출 프롬프트 v10 (2026-12-05).

실연재 코퍼스 30화: 떡밥 28개 중 약 3분의 1이 다음 화에 풀리는 단기 긴장이었고,
"풀렸다"를 기록할 자리가 없어 열린 질문이 쌓이기만 했다. v10 은 두 가지를 더한다.

- ``horizon``: 떡밥 payload 의 선택 필드 ``long``/``short`` — AI 의 참고값. 사람의
  눈으로 고치는 것이 전제다(타임라인에서 열린 화~풀린 화 거리가 진짜 길이다).
- 회수: 추출 요청이 아직 안 풀린 떡밥 목록(``open_questions``)을 싣고, 모델이 그중
  하나의 답을 이 회차에서 찾으면 ``{"question", "answer", "resolves": 순번}`` 떡밥
  후보를 낸다. 서버는 순번을 원래 질문 후보로 풀어 **LLM 판정 없이** 같은 정체성
  그룹으로 잇는다 — 질문(열린 화)과 답(풀린 화)이 한 묶음이 된다.
"""

import asyncio
import json
import unittest

from services.application.app.analysis.extractor import (
    AnalysisExtractionError,
    VersionedPromptAnalysisExtractionAdapter,
    parse_analysis_extraction,
)
from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityRelationVerdict,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.identity_judging import (
    CandidateIdentityJudgingService,
    RESOLUTION_LINK_SOURCE,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
    SnapshotText,
)
from services.application.app.analysis.open_questions import (
    MAX_OPEN_QUESTIONS,
    ProjectOpenQuestions,
)
from services.application.app.analysis.prompt_builder import (
    build_analysis_extract_request,
)
from services.application.app.analysis.prompt_templates import (
    InMemoryPromptTemplateRepository,
    PromptTemplateService,
)
from services.application.app.analysis.schema import (
    InvalidAnalysisPayload,
    validate_candidate_payload,
)
from services.application.app.analysis.service import InMemoryAnalysisRepository
from services.application.app.core_sot.models import SourceRef
from services.llm_gateway.app.provider import FakeLLMProvider, GenerationResult

QUESTION = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION
CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION

_REF = SourceRef(
    id="source-ref-1", project_id="project-1", snapshot_id="snapshot-1",
    block_id="block-1", start_offset=0, end_offset=2, quote="민아",
    content_hash="hash-1",
)


def _content(*candidates):
    return json.dumps({"candidates": list(candidates)}, ensure_ascii=False)


def _item(payload, candidate_type="open_question_observation"):
    return {
        "candidate_type": candidate_type,
        "provenance": "source_observed",
        "confidence": 0.9,
        "source_anchors": [{"source_ref_index": 0}],
        "payload": payload,
    }


def _candidate(cid, payload, *, project_id="p1", candidate_type=QUESTION,
               status=AnalysisCandidateStatus.NEEDS_REVIEW):
    return AnalysisCandidate(
        id=cid, project_id=project_id, job_id="job-1", task_id="task-1",
        candidate_type=candidate_type, action=AnalysisCandidateAction.CREATE,
        status=status, provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.9, source_ref_ids=("ref-1",), payload=payload,
    )


class OpenQuestionPayloadTest(unittest.TestCase):
    """경계: {question} 하위호환 · horizon 은 long|short 만 · answer 는 비지 않은 문자열."""

    def _ok(self, payload):
        return dict(validate_candidate_payload(QUESTION, payload))

    def test_plain_question_still_validates(self):
        self.assertEqual(self._ok({"question": "게이트의 정체는?"}),
                         {"question": "게이트의 정체는?"})

    def test_horizon_and_answer_are_optional_fields(self):
        self.assertEqual(
            self._ok({"question": "q", "horizon": "long", "answer": "a"}),
            {"question": "q", "horizon": "long", "answer": "a"},
        )

    def test_horizon_is_a_closed_pair(self):
        """over-strict 의 짝: 자유 문자열을 받으면 타임라인 분류가 흐려진다."""
        for bad in ("mid", "Long", "장기"):
            with self.subTest(horizon=bad):
                with self.assertRaises(InvalidAnalysisPayload):
                    validate_candidate_payload(QUESTION, {"question": "q", "horizon": bad})

    def test_new_fields_do_not_leak_to_other_types(self):
        with self.assertRaises(InvalidAnalysisPayload):
            validate_candidate_payload(
                CHARACTER, {"name": "n", "observation": "o", "horizon": "long"})


class ResolutionParsingTest(unittest.TestCase):
    OPEN = ("cand-q1", "cand-q2")

    def _parse(self, *items, open_ids=OPEN):
        return parse_analysis_extraction(
            _content(*items), source_refs=(_REF,), open_question_ids=open_ids)

    def test_resolves_index_becomes_the_target_candidate_id(self):
        (draft,) = self._parse(_item(
            {"question": "게이트의 정체는?", "answer": "외계 문명의 실험장", "resolves": 1}))
        self.assertEqual(draft.resolves_candidate_id, "cand-q2")
        # 순번은 요청 로컬 선택자다 — 저장되는 payload 에 남지 않는다.
        self.assertNotIn("resolves", draft.payload)
        self.assertEqual(draft.payload["answer"], "외계 문명의 실험장")

    def test_plain_candidates_carry_no_target(self):
        (draft,) = self._parse(_item({"question": "새 떡밥?", "horizon": "short"}))
        self.assertIsNone(draft.resolves_candidate_id)

    def test_out_of_range_index_is_rejected(self):
        with self.assertRaisesRegex(AnalysisExtractionError, "open_questions"):
            self._parse(_item({"question": "q", "answer": "a", "resolves": 5}))

    def test_resolution_needs_an_answer(self):
        with self.assertRaisesRegex(AnalysisExtractionError, "answer"):
            self._parse(_item({"question": "q", "resolves": 0}))

    def test_only_open_questions_resolve(self):
        # 이유까지 잠근다 — 타입 검사가 빠지면 "answer 없음"으로 우연히 거절되어
        # 엉뚱한 사유가 감사 기록에 남는다(변이 6 에서 확인).
        with self.assertRaisesRegex(AnalysisExtractionError, "only open questions"):
            self._parse(_item({"name": "n", "observation": "o", "resolves": 0},
                              candidate_type="character_observation"))

    def test_index_must_be_an_integer(self):
        for bad in ("0", 0.0, True, None):
            with self.subTest(resolves=bad):
                with self.assertRaises(AnalysisExtractionError):
                    self._parse(_item({"question": "q", "answer": "a", "resolves": bad}))


class OpenQuestionsInTheRequestTest(unittest.TestCase):
    def _request(self, open_questions):
        template = PromptTemplateService(
            InMemoryPromptTemplateRepository()).seed_analysis_extract_v10()
        snapshot = SnapshotText(
            project_id="project-1", snapshot_id="snapshot-1", raw_text="민아는 웃었다.",
            content_hash="hash-1", block_ids=("block-1",),
            open_questions=open_questions,
        )
        return build_analysis_extract_request(
            snapshot=snapshot, source_refs=(_REF,), prompt_template=template)

    def test_open_questions_ride_with_request_local_indexes_only(self):
        request = self._request((("cand-q1", "게이트의 정체는?"),
                                 ("cand-q2", "1위의 정체는?")))
        payload = json.loads(request.messages[1].content)
        self.assertEqual(payload["open_questions"], [
            {"question_index": 0, "question": "게이트의 정체는?"},
            {"question_index": 1, "question": "1위의 정체는?"},
        ])
        # 서버 id 는 모델 경계를 넘지 않는다(v7 원칙).
        self.assertNotIn("cand-q1", request.messages[1].content)
        keys = list(payload)
        self.assertLess(keys.index("open_questions"), keys.index("source_ref_catalog"))

    def test_no_open_questions_leaves_the_key_out(self):
        payload = json.loads(self._request(()).messages[1].content)
        self.assertNotIn("open_questions", payload)


class _OneRefCatalog:
    def list_source_refs(self, *, project_id, snapshot_id):
        return (_REF,)


class RepairKeepsTheThreadsTest(unittest.TestCase):
    """v1.9.6: 형식 오류 뒤 repair 재요청도 이름·떡밥 목록을 싣고 회수를 푼다.

    - under-strict: repair 가 목록을 안 실으면 둘째 셀의 payload 단정이, 회수를
      안 풀면 첫 셀의 ``resolves_candidate_id`` 단정이 실패한다.
    - over-strict: 목록이 없던 요청의 repair 에 빈 키를 만들어 넣으면 셋째 셀이 실패한다.
    """

    def _extract(self, *, open_questions=(), names=()):
        provider = FakeLLMProvider([
            GenerationResult(model="m", content="not json", finish_reason="stop"),
            GenerationResult(model="m", finish_reason="stop", content=_content(
                _item({"question": "게이트의 정체는?", "answer": "실험장", "resolves": 0})
                if open_questions else _item({"question": "새 떡밥?"}))),
        ])
        templates = PromptTemplateService(InMemoryPromptTemplateRepository())
        templates.seed_analysis_extract_v10()
        adapter = VersionedPromptAnalysisExtractionAdapter(
            provider, prompt_templates=templates, source_ref_catalog=_OneRefCatalog())
        drafts = asyncio.run(adapter.extract(SnapshotText(
            project_id="project-1", snapshot_id="snapshot-1", raw_text="민아",
            content_hash="hash-1", block_ids=("block-1",),
            open_questions=open_questions, known_character_names=names,
        )))
        return drafts, json.loads(provider.requests[1].messages[1].content)

    def test_a_repaired_answer_still_resolves_its_question(self):
        (draft,), _ = self._extract(open_questions=(("cand-q1", "게이트의 정체는?"),))
        self.assertEqual(draft.resolves_candidate_id, "cand-q1")

    def test_the_repair_request_carries_names_and_open_questions(self):
        _, repair = self._extract(
            open_questions=(("cand-q1", "게이트의 정체는?"),), names=("민아",))
        self.assertEqual(repair["known_character_names"], ["민아"])
        self.assertEqual(repair["open_questions"],
                         [{"question_index": 0, "question": "게이트의 정체는?"}])
        self.assertNotIn("cand-q1", json.dumps(repair, ensure_ascii=False))

    def test_a_request_without_lists_repairs_without_them(self):
        _, repair = self._extract()
        self.assertNotIn("open_questions", repair)
        self.assertNotIn("known_character_names", repair)


class ResolutionLinkTest(unittest.TestCase):
    def setUp(self):
        self.groups = CandidateIdentityGroupService(
            InMemoryCandidateIdentityGroupRepository())
        self.repo = InMemoryAnalysisRepository()
        self.service = CandidateIdentityJudgingService(
            group_service=self.groups, candidate_repository=self.repo)

    def _store(self, *candidates):
        for candidate in candidates:
            self.repo.put_candidate(candidate, logical_key=candidate.id)

    def test_answer_and_question_join_one_group_without_a_judge(self):
        """under-strict: 연결을 지우면 그룹이 없어 실패한다. judge 가 없는
        서비스로 도는 것 자체가 'LLM 판정 없이'의 단정이다."""
        self._store(_candidate("cand-q", {"question": "게이트의 정체는?"}),
                    _candidate("cand-a", {"question": "게이트의 정체는?", "answer": "실험장"}))

        self.service.link_resolution(
            project_id="p1", answer_candidate_id="cand-a", question_candidate_id="cand-q")

        (group,) = self.groups.list_groups("p1")
        self.assertEqual(
            {m.candidate_id for m in self.groups.list_members("p1", group.group_id)},
            {"cand-q", "cand-a"})
        (relation,) = self.groups.list_relations("p1")
        self.assertEqual(relation.verdict, IdentityRelationVerdict.SAME)
        self.assertEqual(relation.source, RESOLUTION_LINK_SOURCE)

    def test_linking_twice_is_idempotent(self):
        self._store(_candidate("cand-q", {"question": "q"}),
                    _candidate("cand-a", {"question": "q", "answer": "a"}))
        for _ in range(2):
            self.service.link_resolution(
                project_id="p1", answer_candidate_id="cand-a", question_candidate_id="cand-q")
        self.assertEqual(len(self.groups.list_relations("p1")), 1)
        self.assertEqual(len(self.groups.list_groups("p1")), 1)

    def test_a_vanished_or_other_project_question_is_skipped_not_raised(self):
        """질문이 그 사이 승인·거절됐거나(needs_review 이탈) 다른 프로젝트면
        잇지 않는다 — 분석 job 은 이미 성공했고 연결은 부가 정보다."""
        self._store(
            _candidate("cand-q", {"question": "q"}, status=AnalysisCandidateStatus.REJECTED),
            _candidate("cand-x", {"question": "q"}, project_id="p2"),
            _candidate("cand-a", {"question": "q", "answer": "a"}))
        for target in ("cand-q", "cand-x", "cand-missing"):
            self.service.link_resolution(
                project_id="p1", answer_candidate_id="cand-a", question_candidate_id=target)
        self.assertEqual(self.groups.list_relations("p1"), ())


class ProjectOpenQuestionsTest(unittest.TestCase):
    def setUp(self):
        self.groups = CandidateIdentityGroupService(
            InMemoryCandidateIdentityGroupRepository())
        self.repo = InMemoryAnalysisRepository()
        self.provider = ProjectOpenQuestions(candidates=self.repo, groups=self.groups)

    def _store(self, *candidates):
        for candidate in candidates:
            self.repo.put_candidate(candidate, logical_key=candidate.id)

    def test_unanswered_questions_newest_first(self):
        self._store(_candidate("cand-1", {"question": "첫 떡밥"}),
                    _candidate("cand-2", {"question": "둘째 떡밥"}),
                    _candidate("cand-c", {"name": "n", "observation": "o"},
                               candidate_type=CHARACTER),
                    _candidate("cand-o", {"question": "남의 떡밥"}, project_id="p2"))
        self.assertEqual(self.provider.list_open_questions("p1"),
                         (("cand-2", "둘째 떡밥"), ("cand-1", "첫 떡밥")))

    def test_answered_threads_are_not_offered_again(self):
        """회수된 떡밥을 다시 내밀면 모델이 같은 답을 화마다 또 낸다.
        under-strict: 그룹 검사를 지우면 cand-q 가 남아 실패한다."""
        self._store(_candidate("cand-q", {"question": "q"}),
                    _candidate("cand-a", {"question": "q", "answer": "a"}),
                    _candidate("cand-open", {"question": "아직 열린 떡밥"}))
        CandidateIdentityJudgingService(
            group_service=self.groups, candidate_repository=self.repo,
        ).link_resolution(project_id="p1", answer_candidate_id="cand-a",
                          question_candidate_id="cand-q")
        self.assertEqual(self.provider.list_open_questions("p1"),
                         (("cand-open", "아직 열린 떡밥"),))

    def test_the_list_is_capped(self):
        self._store(*(_candidate(f"cand-{i:03d}", {"question": f"q{i}"})
                      for i in range(MAX_OPEN_QUESTIONS + 5)))
        self.assertEqual(len(self.provider.list_open_questions("p1")), MAX_OPEN_QUESTIONS)


if __name__ == "__main__":
    unittest.main()


class DeployedAssemblyWiresOpenQuestionsTest(unittest.TestCase):
    """create_app 의 분석 실행기(분석 워커가 빌린다)에 미회수 떡밥 공급자가
    붙어 있다. under-strict: 조립에서 빼면 v10 이 목록 없이 돌아 회수를 못 한다."""

    def test_the_worker_runner_carries_the_open_questions_provider(self):
        import os
        from unittest import mock

        from services.application.app.main import create_app

        with mock.patch.dict(os.environ, {"LLM_GATEWAY_BASE_URL": "http://gw"}):
            app = create_app(include_product=False, include_admin=False)
        runner = app.state.analysis_run_worker._runner
        self.assertIsInstance(runner._open_questions, ProjectOpenQuestions)
