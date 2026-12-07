"""인물 역할(role)과 호칭 빼기 — 호칭 갈래 브리프 B + 역할 태그 (2026-12-07 오너 결정).

실연재 코퍼스 30화: 1화가 이름 대신 `주인공` 을 쓰면 그 말이 기존 이름 목록에 실려
다음 회차도 `주인공` 을 썼고, 갈래가 9화까지 이어졌다.

- B: 기존 이름 목록(``known_names``)은 정해 둔 호칭·역할 말을 싣지 않는다.
- 역할 태그: 인물 payload 의 선택 필드 ``role`` (lead|supporting|minor|extra =
  주연·조연·단역·엑스트라). 추출 프롬프트 v11 이 채우는 AI 참고값이다.
"""

import json
import unittest

from services.application.app.analysis.extractor import (
    AnalysisExtractionError,
    parse_analysis_extraction,
)
from services.application.app.analysis.known_names import (
    CHARACTER_LABEL_WORDS,
    ProjectKnownCharacterNames,
)
from services.application.app.analysis.models import AnalysisCandidateType
from services.application.app.analysis.schema import (
    InvalidAnalysisPayload,
    validate_candidate_payload,
)
from services.application.app.core_sot.models import SourceRef
from tests.test_analysis_known_names import _Candidates, _Memories, _Memory, _candidate

CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
ROLES = ("lead", "supporting", "minor", "extra")

_REF = SourceRef(
    id="source-ref-1", project_id="project-1", snapshot_id="snapshot-1",
    block_id="block-1", start_offset=0, end_offset=2, quote="민아",
    content_hash="hash-1",
)


class CharacterRolePayloadTest(unittest.TestCase):
    """role 은 인물에만, 닫힌 넷 중 하나로, 선택이다."""

    def test_each_role_is_accepted_and_kept(self):
        for role in ROLES:
            with self.subTest(role=role):
                normalized = validate_candidate_payload(
                    CHARACTER, {"name": "민아", "observation": "o", "role": role})
                self.assertEqual(normalized["role"], role)

    def test_role_is_optional(self):
        self.assertEqual(
            dict(validate_candidate_payload(
                CHARACTER, {"name": "민아", "observation": "o"})),
            {"name": "민아", "observation": "o"})

    def test_role_is_a_closed_set(self):
        # under-strict: 자유 문자열을 받으면 "주연"·"main" 이 섞여 분류가 흐려진다.
        for bad in ("주연", "main", "protagonist", "LEAD", ""):
            with self.subTest(role=bad):
                with self.assertRaises(InvalidAnalysisPayload):
                    validate_candidate_payload(
                        CHARACTER, {"name": "민아", "observation": "o", "role": bad})

    def test_role_is_character_only(self):
        for candidate_type, payload in (
            (AnalysisCandidateType.EVENT_OBSERVATION, {"event": "e", "role": "lead"}),
            (AnalysisCandidateType.OPEN_QUESTION_OBSERVATION,
             {"question": "q", "role": "lead"}),
        ):
            with self.subTest(candidate_type=candidate_type.value):
                with self.assertRaises(InvalidAnalysisPayload):
                    validate_candidate_payload(candidate_type, payload)

    def test_the_extractor_keeps_a_model_role(self):
        """동명이인 태그와 달리 role 은 모델이 쓰는 칸이다 — 버리지 않는다."""
        content = json.dumps({"candidates": [{
            "candidate_type": "character_observation",
            "provenance": "source_observed", "confidence": 0.9,
            "source_anchors": [{"source_ref_index": 0}],
            "payload": {"name": "민아", "observation": "o", "role": "lead"},
        }]}, ensure_ascii=False)
        (draft,) = parse_analysis_extraction(content, source_refs=(_REF,))
        self.assertEqual(draft.payload["role"], "lead")


def _parse_one(candidate):
    content = json.dumps({"candidates": [candidate]}, ensure_ascii=False)
    (draft,) = parse_analysis_extraction(content, source_refs=(_REF,))
    return draft


def _character(payload, **top):
    return {"candidate_type": "character_observation",
            "provenance": "source_observed", "confidence": 0.9,
            "source_anchors": [{"source_ref_index": 0}], "payload": payload, **top}


class ExtractorToleratesRoleSlipsTest(unittest.TestCase):
    """v1.9.14 30화 실측: 모델이 role 을 후보 옆에 적어 회차 27개 중 11개가 repair 를
    한 번 더 불렀다(v10 은 30개 중 0~1). 역할은 참고값이라 회차를 실패시키지 않는다."""

    def test_a_role_beside_the_payload_moves_into_it(self):
        # under-strict: 옮기지 않으면 후보 키 검사가 응답 전체를 거절한다.
        draft = _parse_one(_character({"name": "민아", "observation": "o"}, role="lead"))
        self.assertEqual(draft.payload["role"], "lead")

    def test_the_payload_role_wins_over_one_beside_it(self):
        draft = _parse_one(_character(
            {"name": "민아", "observation": "o", "role": "minor"}, role="lead"))
        self.assertEqual(draft.payload["role"], "minor")

    def test_an_unknown_role_is_dropped_not_fatal(self):
        for bad in ("antagonist", "주연", "", 3, ["lead"], None):
            with self.subTest(role=bad):
                draft = _parse_one(_character(
                    {"name": "민아", "observation": "o", "role": bad}))
                self.assertEqual(dict(draft.payload), {"name": "민아", "observation": "o"})

    def test_a_role_on_a_non_character_is_dropped(self):
        draft = _parse_one({
            "candidate_type": "event_observation", "provenance": "source_observed",
            "confidence": 0.9, "source_anchors": [{"source_ref_index": 0}],
            "payload": {"event": "e", "role": "lead"}, "role": "lead"})
        self.assertEqual(dict(draft.payload), {"event": "e"})

    def test_other_stray_candidate_fields_are_still_rejected(self):
        # over-strict: 관용은 role 하나뿐이다 — 후보 키 검사를 통째로 풀면 이 셀이 실패한다.
        for top in ({"mood": "calm"}, {"mood": "calm", "role": "lead"}):
            with self.subTest(top=top):
                with self.assertRaises(AnalysisExtractionError):
                    _parse_one(_character({"name": "민아", "observation": "o"}, **top))


class KnownNamesLeaveLabelsOutTest(unittest.TestCase):
    def _names(self, candidates=(), memories=()):
        return ProjectKnownCharacterNames(
            candidates=_Candidates(*candidates), memory=_Memories(*memories),
        ).list_known_character_names("p1")

    def test_label_words_are_not_listed_as_names(self):
        """under-strict: 호칭이 목록에 실리면 v10 규칙("이름이 목록에 있으면 호칭을
        쓰지 말라")이 걸리지 않아 갈래가 이어진다. 공백·대소문자 흔들림도 같은 말이다."""
        names = self._names(
            candidates=(
                _candidate("c1", "주인공"), _candidate("c2", "주인공"),
                _candidate("c3", "주 인 공"), _candidate("c4", "나"),
                _candidate("c5", "엑스트라"), _candidate("c6", "민아"),
            ),
            memories=(_Memory("조연"), _Memory("단역"), _Memory("주연")),
        )
        self.assertEqual(names, ("민아",))

    def test_names_that_merely_contain_a_label_are_kept(self):
        """over-strict: 포함이 아니라 정확히 같을 때만 뺀다 — `나연`·`주인공의 형`
        은 이름이다(부분 일치로 넓히면 이 셀이 실패한다)."""
        names = self._names(candidates=(
            _candidate("c1", "나연"), _candidate("c2", "주인공의 형"),
        ))
        self.assertEqual(set(names), {"나연", "주인공의 형"})

    def test_the_owner_named_role_words_are_all_in_the_list(self):
        for word in ("나", "주인공", "주연", "조연", "단역", "엑스트라"):
            with self.subTest(word=word):
                self.assertIn(word, CHARACTER_LABEL_WORDS)


if __name__ == "__main__":
    unittest.main()
