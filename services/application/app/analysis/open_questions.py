"""아직 안 풀린 떡밥 — 추출 프롬프트 v10(2026-12-05)의 회수 입력.

추출기는 한 회차만 본다. 이 목록을 함께 받아야 "이 회차가 2화 떡밥의 답"을 지목할
수 있다(실연재 코퍼스: 떡밥 28개가 회수 기록 없이 쌓이기만 했다).

원천은 검토를 기다리는 떡밥 후보다. 이미 답을 가진 후보, 그리고 답을 가진 후보와
같은 정체성 그룹에 묶인 후보(= 회수된 떡밥)는 빼야 한다 — 다시 내밀면 모델이 같은
답을 화마다 또 낸다. 정본(승인된) 떡밥의 회수는 이 슬라이스 밖이다.
"""

from __future__ import annotations

from typing import Protocol

from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityGroupStatus,
)
from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateType,
)

#: 프롬프트에 싣는 떡밥 수 상한 — 토큰 예산 보호. 최근 것부터 싣는다.
MAX_OPEN_QUESTIONS = 30


class _NeedsReviewCandidates(Protocol):
    def list_needs_review_candidates(
        self, project_id: str
    ) -> tuple[AnalysisCandidate, ...]: ...


class ProjectOpenQuestions:
    def __init__(
        self, *, candidates: _NeedsReviewCandidates,
        groups: CandidateIdentityGroupService,
    ) -> None:
        self._candidates = candidates
        self._groups = groups

    def list_open_questions(self, project_id: str) -> tuple[tuple[str, str], ...]:
        questions = [
            candidate
            for candidate in self._candidates.list_needs_review_candidates(project_id)
            if candidate.candidate_type
            is AnalysisCandidateType.OPEN_QUESTION_OBSERVATION
        ]
        answered = {c.id for c in questions if "answer" in c.payload}
        resolved = set(answered)
        for group in self._groups.list_groups(project_id):
            if group.status is IdentityGroupStatus.CLOSED:
                continue
            members = {
                member.candidate_id
                for member in self._groups.list_members(project_id, group.group_id)
            }
            if members & answered:
                resolved |= members
        # 후보 id 는 생성 순(Mongo ObjectId)이라 역순이 최근 회차부터다.
        open_ = sorted(
            (c for c in questions if c.id not in resolved),
            key=lambda c: c.id, reverse=True,
        )
        return tuple(
            (c.id, str(c.payload["question"])) for c in open_[:MAX_OPEN_QUESTIONS]
        )
