"""Recovery store for unaccepted Writing candidates.

Decision brief ``docs/plans/unaccepted-candidate-persistence-decisions.md``
(D0=B / D1=B / D2=A, 2026-07-20). A generated candidate lives only in memory
until ``accept`` mints a ``draft_version``; refreshing or navigating away
loses it. This store is the pre-dogfood safety net: every ``generate`` appends
the candidate to a **Core-SOT-external** ``writing_drafts_scratch`` collection
keyed by ``(project_id, draft_id)``, so the editor can offer to recover the
draft. It is explicitly NOT the canonical (version/snapshot) store.

D1=B keeps a short **history** per draft (not just the last one), so the per
-draft entries are capped (``MAX_SCRATCH_PER_DRAFT``) to bound growth. On
``accept`` success only the **accepted item** (matching ``request_id``) is
cleared — other generated candidates stay recoverable (async-pad D2=A, SoT
v1.7.25). The retention policy (cap value, per-item accept-clear, no time-based
expiry) is ratified into the SoT (v1.7.20 → v1.7.25).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Protocol
from uuid import uuid4

# Default per-draft history cap, overridable via WRITING_SCRATCH_MAX_PER_DRAFT
# (owner: "how many drafts are worth keeping differs per person" — the value is
# still provisional pending SoT ratification, so it is tunable without a code
# change). Bounds the unbounded append growth that D1=B (history) allows.
MAX_SCRATCH_PER_DRAFT = 20


@dataclass(frozen=True, slots=True)
class ScratchCandidate:
    id: str
    project_id: str
    draft_id: str
    request_id: str
    task_type: str
    output_type: str
    instruction: str
    candidate_text: str
    created_at: datetime
    # W3 intent is selected at generate time and must survive through the pad;
    # nullable keeps legacy rows readable.
    intent: str | None = None
    # Required to accept recovered start_next_unit candidates; nullable keeps
    # pre-W3/pad rows copy-only or append-only as before.
    next_unit: dict[str, str | None] | None = None
    # Async pad seam (async-generation-pad D7): the version the candidate was
    # generated against, so the pad can show "이 version 기준으로 생성됨".
    # Additive + nullable like ``intent`` — pre-pad records read as None.
    version_id: str | None = None
    # revise_text(오너 2026-12-02): 수정안을 나중에 패드에서 적용하려면 어느 구간을
    # 바꿀지 알아야 한다 — 고친 원문과 그 시작 위치. 이어쓰기 항목은 None.
    target_text: str | None = None
    target_start: int | None = None


class WritingScratchRepository(Protocol):
    def add(self, entry: ScratchCandidate) -> None: ...
    def list_for_draft(
        self, project_id: str, draft_id: str
    ) -> tuple[ScratchCandidate, ...]: ...
    def delete_for_draft(self, project_id: str, draft_id: str) -> int: ...
    def delete_for_request(
        self, project_id: str, draft_id: str, request_id: str
    ) -> int: ...
    def delete_one(self, project_id: str, scratch_id: str) -> bool: ...
    def delete_ids(self, ids: tuple[str, ...]) -> None: ...

    def purge_project(self, project_id: str) -> None: ...


class InMemoryWritingScratchRepository:
    def __init__(self) -> None:
        self.entries: dict[str, ScratchCandidate] = {}

    def add(self, entry: ScratchCandidate) -> None:
        self.entries[entry.id] = entry

    def list_for_draft(
        self, project_id: str, draft_id: str
    ) -> tuple[ScratchCandidate, ...]:
        return tuple(sorted(
            (e for e in self.entries.values()
             if e.project_id == project_id and e.draft_id == draft_id),
            key=lambda e: (e.created_at, e.id),
            reverse=True,
        ))

    def delete_for_draft(self, project_id: str, draft_id: str) -> int:
        victims = [
            e.id for e in self.entries.values()
            if e.project_id == project_id and e.draft_id == draft_id
        ]
        for entry_id in victims:
            del self.entries[entry_id]
        return len(victims)

    def delete_for_request(
        self, project_id: str, draft_id: str, request_id: str
    ) -> int:
        victims = [
            e.id for e in self.entries.values()
            if e.project_id == project_id and e.draft_id == draft_id
            and e.request_id == request_id
        ]
        for entry_id in victims:
            del self.entries[entry_id]
        return len(victims)

    def delete_one(self, project_id: str, scratch_id: str) -> bool:
        # Per-item explicit discard (2026-08-26 dogfood). Scoped by project —
        # the pad only ever names its own project's ids, and a cross-project id
        # must read as "not found", same isolation as the job endpoints.
        entry = self.entries.get(scratch_id)
        if entry is None or entry.project_id != project_id:
            return False
        del self.entries[scratch_id]
        return True

    def delete_ids(self, ids: tuple[str, ...]) -> None:
        for entry_id in ids:
            self.entries.pop(entry_id, None)

    def purge_project(self, project_id: str) -> None:
        # D8-6b-2: project 의 scratch 전부 파기(직접 project_id 스코프).
        victims = [eid for eid, e in self.entries.items() if e.project_id == project_id]
        for eid in victims:
            del self.entries[eid]


class WritingScratchService:
    def __init__(
        self, repository: WritingScratchRepository, *,
        clock: Callable[[], datetime] | None = None,
        id_factory: Callable[[], str] | None = None,
        max_per_draft: int = MAX_SCRATCH_PER_DRAFT,
    ) -> None:
        # A cap below 1 would make every save trim itself away (or, negative,
        # trim nonsensically) — a misconfigured safety net that silently discards
        # exactly what it exists to protect. Fail loudly at construction instead.
        if max_per_draft < 1:
            raise ValueError(
                f"max_per_draft must be >= 1, got {max_per_draft} "
                "(when configured from the environment, this is "
                "WRITING_SCRATCH_MAX_PER_DRAFT)"
            )
        self._repo = repository
        self._clock = clock or (lambda: datetime.now(UTC))
        self._id_factory = id_factory or (lambda: "wds:" + uuid4().hex)
        self._max_per_draft = max_per_draft

    def purge_project(self, *, project_id: str) -> None:
        # D8-6b-2: project 전체 파기의 scratch 다리. endpoint(D8-6d)가 호출한다.
        self._repo.purge_project(project_id)

    def save(
        self, *, project_id: str, draft_id: str, request_id: str,
        task_type: str, output_type: str, instruction: str,
        candidate_text: str, intent: str | None = None,
        next_unit: dict[str, str | None] | None = None,
        version_id: str | None = None,
        target_text: str | None = None,
        target_start: int | None = None,
    ) -> ScratchCandidate:
        entry = ScratchCandidate(
            id=self._id_factory(),
            project_id=project_id,
            draft_id=draft_id,
            request_id=request_id,
            task_type=task_type,
            output_type=output_type,
            instruction=instruction,
            candidate_text=candidate_text,
            created_at=self._clock(),
            intent=intent,
            next_unit=next_unit,
            version_id=version_id,
            target_text=target_text,
            target_start=target_start,
        )
        self._repo.add(entry)
        self._trim(project_id, draft_id)
        return entry

    def list_for_draft(
        self, project_id: str, draft_id: str
    ) -> tuple[ScratchCandidate, ...]:
        return self._repo.list_for_draft(project_id, draft_id)

    def clear_draft(self, project_id: str, draft_id: str) -> int:
        return self._repo.delete_for_draft(project_id, draft_id)

    def clear_accepted_item(
        self, project_id: str, draft_id: str, request_id: str
    ) -> int:
        # Async-pad D2=A: an accept only retires the *accepted* candidate, not
        # the draft's whole scratch history. Other generated candidates stay
        # recoverable (they remain valuable to copy — the pad's reason to exist).
        # No matching entry → no-op (returns 0).
        return self._repo.delete_for_request(project_id, draft_id, request_id)

    def discard_item(self, project_id: str, scratch_id: str) -> bool:
        # Per-item explicit discard — the pad's [버리기]. Retires exactly one
        # entry by id; siblings survive (same D2=A spirit as accept-clear).
        # Unknown id or another project's id → False (caller maps to 404).
        return self._repo.delete_one(project_id, scratch_id)

    def _trim(self, project_id: str, draft_id: str) -> None:
        # Keep only the newest ``max_per_draft`` entries; drop the oldest excess.
        entries = self._repo.list_for_draft(project_id, draft_id)
        if len(entries) <= self._max_per_draft:
            return
        stale = tuple(e.id for e in entries[self._max_per_draft:])
        self._repo.delete_ids(stale)
