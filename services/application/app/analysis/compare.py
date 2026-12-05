"""Phase 2B.3: candidate ↔ canonical-memory compare and action proposals.

Given an analysis job's candidates and the existing canonical memory store,
produce one action proposal per candidate. The judgment is a hybrid (D3=A):

* the deterministic scope key (D2=A, character-only) decides *which* canonical
  memories a candidate could refer to;
* if none match and an alias matcher is configured (2B.7 D1=A/D2=A, off by
  default), a semantic query decides whether a differently-named canonical
  character is the same subject; a hit becomes ``conflict`` for merge/split
  review (never an automatic merge), otherwise the action is ``create``;
* if none match, the action is ``create`` deterministically (no LLM);
* if exactly one matches, an injected ``CompareJudge`` (terminal-JSON LLM,
  D1=A) labels it ``update``/``add_evidence``/``no_change``/``conflict``;
* if several canonical memories share the identity (2B.1 allowed duplicate
  canonical per scope), that ambiguous store state is surfaced deterministically
  as ``conflict`` for later reconciliation (2B.4 / merge-split review).

This slice produces *proposals only* (D4=A). It never writes to the memory
store — versioned upsert is 2B.4. ``merge``/``split`` are review-only and not
emitted here.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from enum import StrEnum
from typing import Awaitable, Protocol

from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateType,
)
from services.application.app.memory.models import MemoryEntry, MemoryStatus
from services.application.app.memory.scope import MemoryScope, derive_scope
from services.application.app.memory.service import MemoryService


class CompareAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    ADD_EVIDENCE = "add_evidence"
    NO_CHANGE = "no_change"
    CONFLICT = "conflict"


# Actions the LLM judge is allowed to return for a matched pair. ``create`` is
# deterministic (no match) and must never come from the judge.
JUDGE_ACTIONS = frozenset(
    {
        CompareAction.UPDATE,
        CompareAction.ADD_EVIDENCE,
        CompareAction.NO_CHANGE,
        CompareAction.CONFLICT,
    }
)


class AnalysisCompareError(Exception):
    pass


class CompareJudgeNotConfigured(AnalysisCompareError):
    """A candidate matched an existing memory but no judge was configured."""


class InvalidJudgeResult(AnalysisCompareError):
    """The judge returned an action outside the allowed matched-pair set."""


@dataclass(frozen=True, slots=True)
class JudgeResult:
    action: CompareAction
    rationale: str


@dataclass(frozen=True, slots=True)
class ActionProposal:
    candidate_id: str
    candidate_type: AnalysisCandidateType
    action: CompareAction
    matched_memory_id: str | None
    rationale: str


class CompareJudge(Protocol):
    # May be sync (fake) or async (the terminal-JSON Gateway judge); the service
    # awaits the result when it is awaitable, so either shape fits the seam.
    def judge(
        self, *, candidate: AnalysisCandidate, memory: MemoryEntry
    ) -> JudgeResult | Awaitable[JudgeResult]: ...


class SemanticMemoryMatcher(Protocol):
    """Phase 2B.6 (D1=A): identity resolution for scope-less candidates.

    event/open_question have no deterministic scope key, so instead of always
    treating them as new, a semantic backend queries the memory vector index for
    the closest prior canonical memory of the same type. Returns the matched
    canonical memories (top-1 per D6=A; empty when nothing clears the threshold),
    which then flow through the same 0/1 judge logic as the character path.
    """

    def match(
        self, *, project_id: str, job_id: str, candidate: AnalysisCandidate
    ) -> tuple[MemoryEntry, ...]: ...


class CharacterIdentityVerifier(Protocol):
    def supports_same_identity(
        self, *, candidate: AnalysisCandidate, memory: MemoryEntry
    ) -> bool: ...


class AnalysisCompareService:
    def __init__(
        self,
        *,
        memory_service: MemoryService,
        judge: CompareJudge | None = None,
        semantic_matcher: SemanticMemoryMatcher | None = None,
        alias_matcher: SemanticMemoryMatcher | None = None,
        homonym_verifier: CharacterIdentityVerifier | None = None,
    ) -> None:
        self._memory = memory_service
        self._judge = judge
        # Phase 2B.6 (D4=A): off by default. Without a matcher, scope-less
        # candidates (event/open_question) stay always-create, exactly as before.
        self._semantic_matcher = semantic_matcher
        # Phase 2B.7 (D1=A/D2=A/D4/D5): character alias detection, off by default.
        # When the deterministic name key finds no same-name canonical, this
        # (separately-thresholded) matcher checks whether a differently-named
        # canonical character is the same subject. A hit is surfaced as conflict
        # for merge/split review — never an automatic merge (D2=A boundary).
        self._alias_matcher = alias_matcher
        self._homonym_verifier = homonym_verifier

    async def compare_job(
        self,
        *,
        project_id: str,
        job_id: str,
        candidates: tuple[AnalysisCandidate, ...],
    ) -> tuple[ActionProposal, ...]:
        proposals: list[ActionProposal] = []
        for candidate in candidates:
            proposals.append(
                await self._compare_candidate(project_id, job_id, candidate)
            )
        return tuple(proposals)

    @property
    def has_judge(self) -> bool:
        """정체성 그룹 Slice 5 — 남은 멤버 판정 전 fail-fast(503) 의사결정용."""
        return self._judge is not None

    async def judge_against(
        self, *, candidate: AnalysisCandidate, memory: MemoryEntry
    ) -> ActionProposal:
        """정체성 그룹 Slice 5(그룹 승인) — 강제 대상 판정.

        대상 canonical은 그룹이 정한다(첫 eligible 멤버의 승격/채택). 그래서
        ``_compare_candidate`` 의 결정적 대상 찾기(scope matcher·create
        폴스루·중복 conflict)를 거치지 않고 judge seam만 재사용한다 — 그룹
        승인이 두 번째 canonical을 만들지 않는 것(계획 "canonical 중복 생성
        방지")이 이 분기의 이유다. 검증(판정 축 4값)은 같은 규칙을 쓴다.
        """
        if self._judge is None:
            raise CompareJudgeNotConfigured(
                "a candidate must be judged but no compare judge is configured"
            )
        result = self._judge.judge(candidate=candidate, memory=memory)
        if inspect.isawaitable(result):
            result = await result
        if result.action not in JUDGE_ACTIONS:
            raise InvalidJudgeResult(
                f"judge returned {result.action.value}, which is not a valid "
                "matched-pair action"
            )
        return ActionProposal(
            candidate_id=candidate.id,
            candidate_type=candidate.candidate_type,
            action=result.action,
            matched_memory_id=memory.id,
            rationale=result.rationale,
        )

    async def _compare_candidate(
        self, project_id: str, job_id: str, candidate: AnalysisCandidate
    ) -> ActionProposal:
        scope = derive_scope(candidate.candidate_type, candidate.payload)
        matches = self._find_matches(project_id, job_id, candidate, scope)
        if not matches:
            # Phase 2B.7 (D1=A/D2=A/D3=A): character alias detection. The
            # deterministic name key found no same-name canonical (scope is not
            # None ⇒ character); an alias matcher (when configured, off by
            # default) checks whether a *differently-named* canonical character
            # is the same subject. A hit is surfaced as ``conflict`` for
            # merge/split review — never an automatic merge — with the matched
            # id carried so the review queue can reconcile it later.
            if scope is not None and self._alias_matcher is not None:
                aliases = self._alias_matcher.match(
                    project_id=project_id, job_id=job_id, candidate=candidate
                )
                if aliases:
                    alias = aliases[0]
                    return ActionProposal(
                        candidate_id=candidate.id,
                        candidate_type=candidate.candidate_type,
                        action=CompareAction.CONFLICT,
                        matched_memory_id=alias.id,
                        rationale=(
                            f"semantic alias candidate: character "
                            f"'{candidate.payload.get('name')}' resembles "
                            f"canonical memory {alias.id}"
                        ),
                    )
            # No deterministic identity match (includes event/open_question,
            # which have no scope key): treat as a new subject.
            return ActionProposal(
                candidate_id=candidate.id,
                candidate_type=candidate.candidate_type,
                action=CompareAction.CREATE,
                matched_memory_id=None,
                rationale="no matching canonical memory for this identity",
            )
        if len(matches) > 1:
            # Ambiguous store state (duplicate canonical per identity, a 2B.1
            # boundary deferred to 2B.3): surface for reconciliation.
            return ActionProposal(
                candidate_id=candidate.id,
                candidate_type=candidate.candidate_type,
                action=CompareAction.CONFLICT,
                matched_memory_id=None,
                rationale=(
                    f"{len(matches)} canonical memories share identity "
                    f"{scope.scope_type}:{scope.scope_id}"
                ),
            )
        memory = matches[0]
        if (
            scope is not None
            and self._homonym_verifier is not None
            and not self._homonym_verifier.supports_same_identity(
                candidate=candidate, memory=memory
            )
        ):
            return ActionProposal(
                candidate_id=candidate.id,
                candidate_type=candidate.candidate_type,
                action=CompareAction.CONFLICT,
                matched_memory_id=memory.id,
                rationale=(
                    "semantic homonym counter-evidence: same normalized name "
                    f"does not clear the identity floor for canonical memory {memory.id}"
                ),
            )
        if self._judge is None:
            raise CompareJudgeNotConfigured(
                "a candidate matched an existing memory but no compare judge "
                "is configured"
            )
        result = self._judge.judge(candidate=candidate, memory=memory)
        if inspect.isawaitable(result):
            result = await result
        if result.action not in JUDGE_ACTIONS:
            raise InvalidJudgeResult(
                f"judge returned {result.action.value}, which is not a valid "
                "matched-pair action"
            )
        return ActionProposal(
            candidate_id=candidate.id,
            candidate_type=candidate.candidate_type,
            action=result.action,
            matched_memory_id=memory.id,
            rationale=result.rationale,
        )

    def _find_matches(
        self,
        project_id: str,
        job_id: str,
        candidate: AnalysisCandidate,
        scope: MemoryScope | None,
    ) -> tuple[MemoryEntry, ...]:
        if scope is None:
            # event/open_question: no deterministic key. Phase 2B.6 (D1=A) —
            # a semantic matcher (when configured, D4=A off by default) resolves
            # the closest prior canonical; otherwise stay always-create.
            if self._semantic_matcher is None:
                return ()
            return self._semantic_matcher.match(
                project_id=project_id, job_id=job_id, candidate=candidate
            )
        return tuple(
            entry
            for entry in self._memory.list_memories(project_id=project_id)
            if entry.status is MemoryStatus.CANONICAL
            # 저장된 scope 가 아니라 본문에서 다시 계산한다 — 정규화 규칙이 바뀌어도
            # (2026-12-05 공백 제거) 옛 정본이 대조에서 빠지지 않는다.
            and derive_scope(entry.memory_type, entry.payload) == scope
            # D6: self-exclusion — a candidate does not compare against the
            # memory its own job promoted (that is always no_change noise).
            and entry.analysis_job_id != job_id
        )
