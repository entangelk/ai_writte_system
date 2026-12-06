import unittest

from services.application.app.analysis.models import AnalysisCandidateType
from services.application.app.memory.scope import (
    MemoryScope,
    character_key,
    derive_scope,
    normalize_name,
)


CHARACTER = AnalysisCandidateType.CHARACTER_OBSERVATION
EVENT = AnalysisCandidateType.EVENT_OBSERVATION
OPEN_QUESTION = AnalysisCandidateType.OPEN_QUESTION_OBSERVATION


class DeriveScopeTest(unittest.TestCase):
    def test_character_scope_over_normalized_name(self):
        scope = derive_scope(CHARACTER, {"name": "  Ariel ", "observation": "x"})
        self.assertEqual(scope, MemoryScope(scope_type="character", scope_id="ariel"))

    def test_name_normalization_is_case_and_whitespace_insensitive(self):
        a = derive_scope(CHARACTER, {"name": "Ariel Song", "observation": "x"})
        b = derive_scope(CHARACTER, {"name": "  ariel   song ", "observation": "y"})
        self.assertEqual(a, b)

    def test_spacing_inside_a_name_does_not_split_the_identity(self):
        """실연재 코퍼스(2026-12-05): 같은 인물이 `홍길동`·`홍 길동` 두 그룹으로
        갈라졌다. under-strict: 공백을 하나로 접기만 하면(종전) 실패한다.
        over-strict: 글자가 다른 이름까지 합치면 아래 단정이 실패한다."""
        a = derive_scope(CHARACTER, {"name": "홍길동", "observation": "x"})
        b = derive_scope(CHARACTER, {"name": "홍 길동", "observation": "y"})
        self.assertEqual(a, b)
        self.assertEqual(normalize_name("홍 길동"), "홍길동")
        self.assertNotEqual(normalize_name("홍길동"), normalize_name("홍길순"))

    def test_homonym_tag_extends_the_key(self):
        """동명이인 브리프 D3=A(2026-12-06). under — 태그를 키에서 빼면 첫 단정이,
        over — 태그 없는 키를 바꾸면(이관 필요) 둘째 단정이 실패한다."""
        tagged = derive_scope(
            CHARACTER, {"name": "홍길동", "observation": "x", "homonym_tag": "형 사"})
        self.assertEqual(tagged.scope_id, "홍길동#형사")
        self.assertEqual(
            derive_scope(CHARACTER, {"name": "홍길동", "observation": "x"}).scope_id,
            "홍길동",
        )
        self.assertEqual(
            derive_scope(CHARACTER, {"name": "홍길동", "observation": "x",
                                     "homonym_tag": "  "}).scope_id,
            "홍길동",
        )
        self.assertEqual(
            character_key({"name": "홍 길동", "homonym_tag": "형사"}),
            character_key({"name": "홍길동", "homonym_tag": " 형사"}),
        )

    def test_event_has_no_deterministic_scope(self):
        # D2=A: event carries only descriptive text, no entity id.
        self.assertIsNone(derive_scope(EVENT, {"event": "the storm hit"}))

    def test_open_question_has_no_deterministic_scope(self):
        self.assertIsNone(
            derive_scope(OPEN_QUESTION, {"question": "who is the traitor?"})
        )

    def test_normalize_name_direct(self):
        # 2026-12-05: 공백을 접지 않고 없앤다(한국어 이름 띄어쓰기 흔들림).
        self.assertEqual(normalize_name("  Foo   Bar "), "foobar")


if __name__ == "__main__":
    unittest.main()
