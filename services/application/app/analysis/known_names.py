"""이 프로젝트가 이미 쓰는 인물 이름 — 추출 프롬프트 v9(2026-12-05)의 입력.

추출기는 한 회차 원고만 본다. 1인칭 회차에서 본문에 이름이 안 나오면 같은 주인공이
"나"·"인물A(주인공)" 로 갈라졌고(실연재 코퍼스 관측), 정체성 그룹은 정규화 이름으로만
인물을 묶으므로 그 갈래를 끝내 잇지 못했다. 이미 쓰인 이름을 추출기에 알려 갈래가
생기는 자리를 막는다.

원천은 둘이다: 검토를 기다리는 인물 후보와, 사람이 승인한 정본 기억. 거절·대체된
것은 이름을 보태지 않는다.

호칭은 싣지 않는다(2026-12-07 호칭 갈래 브리프 B, 오너 결정). 1화가 이름 대신
`주인공` 을 쓰면 그 말이 다음 회차 목록에 이름으로 실려, "이름이 목록에 있으면
호칭을 쓰지 말라"는 규칙이 걸리지 않고 갈래가 몇 화씩 이어졌다(코퍼스 관측).
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Protocol

from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateType,
)
from services.application.app.memory.models import MemoryStatus
from services.application.app.memory.scope import normalize_name

#: 프롬프트에 싣는 이름 수 상한 — 토큰 예산 보호. 장편의 조연이 늘어도 자주 나오는
#: 이름이 앞에 서므로 잘리는 것은 한두 번 스친 이름이다.
MAX_KNOWN_CHARACTER_NAMES = 40

#: 이름이 아니라 호칭·역할인 말 — 정규화 이름(``normalize_name``)으로 비교한다.
#: 역할 말은 인물 payload 의 ``role`` 칸(추출 프롬프트 v11)이 받는다.
CHARACTER_LABEL_WORDS = frozenset(
    normalize_name(word)
    for word in ("나", "주인공", "주연", "조연", "단역", "엑스트라")
)


class _NeedsReviewCandidates(Protocol):
    def list_needs_review_candidates(
        self, project_id: str
    ) -> tuple[AnalysisCandidate, ...]: ...


class _Memories(Protocol):
    def list_memories(self, *, project_id: str) -> tuple[Any, ...]: ...


class ProjectKnownCharacterNames:
    def __init__(
        self, *, candidates: _NeedsReviewCandidates, memory: _Memories
    ) -> None:
        self._candidates = candidates
        self._memory = memory

    def list_known_character_names(self, project_id: str) -> tuple[str, ...]:
        names = [
            candidate.payload.get("name")
            for candidate in self._candidates.list_needs_review_candidates(project_id)
            if candidate.candidate_type is AnalysisCandidateType.CHARACTER_OBSERVATION
        ]
        names += [
            entry.payload.get("name")
            for entry in self._memory.list_memories(project_id=project_id)
            if entry.memory_type is AnalysisCandidateType.CHARACTER_OBSERVATION
            and entry.status is MemoryStatus.CANONICAL
        ]
        # 정규화 키(정체성 그룹과 같은 규칙)로 세고, 표기는 가장 많이 쓰인 것을 쓴다.
        per_key: dict[str, Counter[str]] = {}
        for name in names:
            if not isinstance(name, str) or not name.strip():
                continue
            key = normalize_name(name)
            if key in CHARACTER_LABEL_WORDS:
                continue
            per_key.setdefault(key, Counter())[name.strip()] += 1
        ranked = sorted(
            (
                (-sum(forms.values()), _most_used(forms))
                for forms in per_key.values()
            ),
        )
        return tuple(name for _, name in ranked[:MAX_KNOWN_CHARACTER_NAMES])


def _most_used(forms: Counter[str]) -> str:
    return min(forms, key=lambda form: (-forms[form], form))
