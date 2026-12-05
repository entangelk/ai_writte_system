"""프로젝트가 이미 쓰는 인물 이름 공급자(추출 프롬프트 v9, 2026-12-05).

실연재 코퍼스에서 1인칭 회차의 주인공이 "나"·"인물A(주인공)" 로 갈라졌다 —
추출기가 그 회차 원고만 보고 이 프로젝트의 기존 이름을 몰랐기 때문이다.
"""

import unittest

from services.application.app.analysis.known_names import (
    MAX_KNOWN_CHARACTER_NAMES,
    ProjectKnownCharacterNames,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.memory.models import MemoryStatus

CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
EVENT = AnalysisCandidateType.EVENT_OBSERVATION


def _candidate(cid, name=None, *, project_id="p1", candidate_type=CHARACTER,
               status=AnalysisCandidateStatus.NEEDS_REVIEW):
    payload = ({"name": name, "observation": "관찰"} if candidate_type is CHARACTER
               else {"event": "사건"})
    return AnalysisCandidate(
        id=cid, project_id=project_id, job_id="job-1", task_id="task-1",
        candidate_type=candidate_type, action=AnalysisCandidateAction.CREATE,
        status=status, provenance=AnalysisProvenance.SOURCE_OBSERVED,
        confidence=0.5, source_ref_ids=("ref-1",), payload=payload,
    )


class _Memory:
    """MemoryEntry 중 공급자가 읽는 필드만 가진 대역."""

    def __init__(self, name, *, status=MemoryStatus.CANONICAL,
                 memory_type=CHARACTER, project_id="p1"):
        self.project_id = project_id
        self.memory_type = memory_type
        self.status = status
        self.payload = ({"name": name, "observation": "관찰"}
                        if memory_type is CHARACTER else {"event": "사건"})


class _Candidates:
    def __init__(self, *candidates):
        self._candidates = candidates

    def list_needs_review_candidates(self, project_id):
        return tuple(c for c in self._candidates
                     if c.project_id == project_id
                     and c.status is AnalysisCandidateStatus.NEEDS_REVIEW)


class _Memories:
    def __init__(self, *entries):
        self._entries = entries

    def list_memories(self, *, project_id):
        return tuple(e for e in self._entries if e.project_id == project_id)


class ProjectKnownCharacterNamesTest(unittest.TestCase):
    def _names(self, candidates=(), memories=()):
        return ProjectKnownCharacterNames(
            candidates=_Candidates(*candidates), memory=_Memories(*memories),
        ).list_known_character_names("p1")

    def test_most_frequent_first_across_candidates_and_canonical_memory(self):
        names = self._names(
            candidates=(_candidate("c1", "인물B"), _candidate("c2", "인물A"),
                        _candidate("c3", "인물A")),
            memories=(_Memory("인물A"), _Memory("인물C")),
        )
        self.assertEqual(names, ("인물A", "인물B", "인물C"))

    def test_spelling_variants_collapse_to_the_most_used_form(self):
        """정체성 그룹과 같은 정규화(공백 접기·casefold)로 한 이름이 된다."""
        names = self._names(candidates=(
            _candidate("c1", "Ariel"), _candidate("c2", "Ariel"),
            _candidate("c3", "  ariel "),
        ))
        self.assertEqual(names, ("Ariel",))

    def test_only_this_project_characters_and_live_entries_count(self):
        """over-strict 방향의 짝: 다른 프로젝트·다른 타입·거절 후보·대체된
        기억은 이름을 보태지 않는다(프로젝트 격리는 전 계층 강제)."""
        names = self._names(
            candidates=(
                _candidate("c1", "인물A"),
                _candidate("c2", "남의인물", project_id="p2"),
                _candidate("c3", candidate_type=EVENT),
                _candidate("c4", "거절된인물",
                           status=AnalysisCandidateStatus.REJECTED),
            ),
            memories=(
                _Memory("옛이름", status=MemoryStatus.SUPERSEDED),
                _Memory("남의기억", project_id="p2"),
            ),
        )
        self.assertEqual(names, ("인물A",))

    def test_the_list_is_capped(self):
        many = tuple(_candidate(f"c{i}", f"인물{i:03d}")
                     for i in range(MAX_KNOWN_CHARACTER_NAMES + 10))
        self.assertEqual(len(self._names(candidates=many)),
                         MAX_KNOWN_CHARACTER_NAMES)

    def test_empty_project_has_no_names(self):
        self.assertEqual(self._names(), ())


if __name__ == "__main__":
    unittest.main()


class DeployedAssemblyWiresTheNamesTest(unittest.TestCase):
    """create_app 이 만든 분석 실행기(분석 워커가 그대로 빌리는 것)에 이름
    공급자가 붙어 있다. under-strict: 조립부에서 memory 전달을 빼면 공급자가
    None 이 되어 실패한다 — 그러면 v9 프롬프트가 이름 없이 돌아 갈래가 되살아난다."""

    def test_the_worker_runner_carries_the_names_provider(self):
        import os
        from unittest import mock

        from services.application.app.main import create_app

        with mock.patch.dict(os.environ, {"LLM_GATEWAY_BASE_URL": "http://gw"}):
            app = create_app(include_product=False, include_admin=False)
        runner = app.state.analysis_run_worker._runner
        self.assertIsInstance(runner._known_character_names,
                              ProjectKnownCharacterNames)
