"""Phase 2B.3 deterministic scope key derivation (D2=A / D3=A).

A ``MemoryScope`` is the deterministic identity key used to decide whether an
analysis candidate refers to the *same subject* as an existing canonical
memory. D3=A keeps identity matching deterministic (no embedding); D2=A limits
it to the only taxonomy type with a natural stable identifier:

* ``character_observation`` → scope over the normalized ``name``.
* ``event_observation`` / ``open_question_observation`` carry only descriptive
  text (no entity id), so deterministic identity is not derivable — they get
  ``None`` and are always treated as new (``create``) this slice. Semantic
  resolution for them is a later seam.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from services.application.app.analysis.models import AnalysisCandidateType


@dataclass(frozen=True, slots=True)
class MemoryScope:
    scope_type: str
    scope_id: str


def normalize_name(name: str) -> str:
    """Deterministic name normalization: drop whitespace, casefold.

    공백은 접는 것이 아니라 **없앤다**(2026-12-05 실연재 코퍼스): 한국어 이름은
    띄어쓰기가 흔들려(`홍길동`·`홍 길동`) 같은 인물이 두 정체성으로 갈라졌다.
    저장된 scope 는 이 규칙 이전 값일 수 있으므로 대조하는 쪽은 저장값이 아니라
    본문에서 다시 계산한다(``analysis/compare.py``)."""
    return "".join(name.split()).casefold()


#: 이름 키에서 이름과 동명이인 태그를 가르는 구분자. ``normalize_name`` 이 공백만
#: 지우므로 이름에 ``#`` 이 들어가면 키가 겹칠 수 있다 — 인물 이름에 ``#`` 은 쓰이지
#: 않는다고 본다.
HOMONYM_TAG_SEPARATOR = "#"


def character_key(payload: Mapping[str, Any]) -> str | None:
    """인물의 이름 키 — 정체성 그룹·작품 기억 대조가 함께 쓰는 단 하나의 규칙.

    동명이인 브리프(2026-12-06, D3=A): 정규화 이름에 정규화된 ``homonym_tag`` 를
    붙인다. 태그가 없거나 비어 있으면 이름만이다 — 태그 없는 기존 데이터의 키는
    그대로다(이관 없음)."""
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    key = normalize_name(name)
    tag = payload.get("homonym_tag")
    if isinstance(tag, str) and tag.strip():
        key += HOMONYM_TAG_SEPARATOR + normalize_name(tag)
    return key


def derive_scope(
    memory_type: AnalysisCandidateType, payload: Mapping[str, Any]
) -> MemoryScope | None:
    if memory_type is AnalysisCandidateType.CHARACTER_OBSERVATION:
        key = character_key(payload)
        if key is not None:
            return MemoryScope(scope_type="character", scope_id=key)
    return None
