"""Repository boundary for the Phase 2B.1 canonical memory store."""

from __future__ import annotations

from typing import Protocol

from services.application.app.memory.models import MemoryEntry


class DuplicatePromotionRequest(RuntimeError):
    """Raised when a candidate has already been promoted to a MemoryEntry.

    Defined at the repository boundary so storage-agnostic callers (service)
    can map a unique-index race without depending on a concrete adapter.
    """


class MemoryRepository(Protocol):
    def next_memory_id(self) -> str: ...

    def get_memory(self, memory_id: str) -> MemoryEntry | None: ...

    def list_memories_by_ids(
        self, memory_ids: tuple[str, ...]
    ) -> tuple[MemoryEntry, ...]:
        """``get_memory`` 의 일괄판 — 없는 id 는 빠진다."""

    def find_memory_by_candidate(
        self, project_id: str, source_candidate_id: str
    ) -> str | None: ...

    def list_promoted_candidate_ids(
        self, project_id: str, source_candidate_ids: tuple[str, ...]
    ) -> frozenset[str]:
        """주어진 후보 중 정본으로 승격된 것 — 검토함이 후보마다 왕복하지 않게."""

    def put_memory(self, entry: MemoryEntry) -> None: ...

    def update_memory(self, entry: MemoryEntry) -> None: ...

    def list_memories_for_project(
        self, project_id: str
    ) -> tuple[MemoryEntry, ...]: ...

    def list_resolution_plans(self, project_id: str) -> dict[str, int]: ...

    def put_resolution_plan(self, project_id: str, root_id: str, chapter: int | None) -> bool: ...

    def purge_project(self, project_id: str) -> None: ...
