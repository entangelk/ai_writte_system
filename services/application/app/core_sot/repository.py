"""Repository contract shared by the in-memory and MongoDB adapters.

The service depends only on this interface so the storage backend can be
swapped without touching domain logic. The contract intentionally exposes
narrow, method-based access (no raw collection / dict handles) so the Mongo
adapter can enforce project isolation, transactional save, and idempotency.
"""

from __future__ import annotations

from typing import Protocol

from services.application.app.core_sot.models import (
    Chapter,
    Draft,
    DraftVersion,
    Project,
    ProjectBriefVersion,
    SceneDraft,
    SceneNote,
    SourceBlock,
    SourceRef,
    SourceSnapshot,
    WritingAcceptReceipt,
)


class DuplicateWritingAcceptReceipt(Exception):
    """Raised when a ``start_next_unit`` accept loses a receipt-key race.

    The committed receipt already exists for the same
    ``(project_id, idempotency_key)``. Callers resolve it as an idempotent
    replay of the original unit.
    """


class DuplicateSaveRequest(Exception):
    """Raised when ``record_save`` loses an idempotency-key race.

    The committed ``draft_version`` already exists for the same
    ``(project_id, draft_id, idempotency_key)``. Callers resolve it by
    re-reading the existing version and returning an idempotent replay.
    """


class DuplicateProjectBriefRequest(Exception):
    """Raised when a ProjectBrief version loses a unique-index race."""


class DraftSetChanged(Exception):
    """Raised when an ordered-unit write no longer targets the full draft set."""


class CoreSotRepository(Protocol):
    """Storage operations the Core SOT service requires."""

    def next_project_id(self) -> str: ...

    def next_project_brief_version_id(self) -> str: ...

    def next_chapter_id(self) -> str: ...

    def next_draft_id(self) -> str: ...

    def next_version_id(self) -> str: ...

    def next_snapshot_id(self) -> str: ...

    def next_source_ref_id(self) -> str: ...

    def get_project(self, project_id: str) -> Project | None: ...

    def put_project(self, project: Project) -> None: ...

    def list_projects(self) -> tuple[Project, ...]: ...

    def list_projects_for_owner(self, owner_id: str) -> tuple[Project, ...]: ...

    def purge_project(self, project_id: str) -> None: ...

    def purge_draft(self, project_id: str, draft_id: str) -> None: ...

    def purge_chapter(self, project_id: str, chapter_id: str) -> None: ...

    def get_chapter(self, chapter_id: str) -> Chapter | None: ...

    def put_chapter(self, chapter: Chapter) -> None: ...

    def list_chapters(self, project_id: str) -> tuple[Chapter, ...]: ...

    def replace_chapter_metadata(
        self, project_id: str, chapters: tuple[Chapter, ...]
    ) -> None: ...

    def replace_hierarchy(
        self,
        project_id: str,
        chapters: tuple[Chapter, ...],
        drafts: tuple[Draft, ...],
    ) -> None: ...

    def get_current_project_brief(
        self, project_id: str
    ) -> ProjectBriefVersion | None: ...

    def get_project_brief_version(
        self, version_id: str
    ) -> ProjectBriefVersion | None: ...

    def list_project_brief_versions(
        self, project_id: str
    ) -> tuple[ProjectBriefVersion, ...]: ...

    def find_project_brief_request(
        self, project_id: str, idempotency_key: str
    ) -> str | None: ...

    def record_project_brief(self, brief: ProjectBriefVersion) -> None: ...

    def get_draft(self, draft_id: str) -> Draft | None: ...

    def put_draft(self, draft: Draft) -> None: ...

    def update_draft_finalization(self, previous: Draft, updated: Draft) -> bool: ...

    def list_drafts(self, project_id: str) -> tuple[Draft, ...]: ...

    def replace_draft_metadata(
        self, project_id: str, drafts: tuple[Draft, ...]
    ) -> None: ...

    def ensure_draft_position_index(self) -> None: ...

    def get_scene_note(self, project_id: str, draft_id: str) -> SceneNote | None: ...

    def put_scene_note(self, note: SceneNote) -> None: ...

    def list_scene_notes(self, project_id: str) -> tuple[SceneNote, ...]: ...

    def get_scene_draft(self, project_id: str, draft_id: str) -> SceneDraft | None: ...

    def find_scene_draft_by_request(
        self, project_id: str, request_id: str
    ) -> SceneDraft | None: ...

    def put_scene_draft(self, scene_draft: SceneDraft) -> None: ...

    def record_next_scene_draft(
        self,
        *,
        shifted_drafts: tuple[Draft, ...],
        new_draft: Draft,
        scene_draft: SceneDraft,
    ) -> None:
        """Insert ``new_draft`` (shifting ``shifted_drafts`` up) and its AI
        draft atomically — a Scene never exists without the text it was opened
        for, and the text never exists without its Scene."""

    def version_count(self, draft_id: str) -> int: ...

    def list_versions(self, draft_id: str) -> tuple[DraftVersion, ...]: ...

    def list_versions_for_drafts(
        self, project_id: str, draft_ids: tuple[str, ...]
    ) -> tuple[DraftVersion, ...]:
        """원고 여러 개의 버전을 한 번에 — 목록 응답이 원고마다 왕복하지 않게."""

    def find_save_request(
        self, project_id: str, draft_id: str, idempotency_key: str
    ) -> str | None: ...

    def record_save(
        self,
        *,
        idempotency_key: str,
        version: DraftVersion,
        snapshot: SourceSnapshot,
        blocks: tuple[SourceBlock, ...],
    ) -> None: ...

    def record_start_next_unit(
        self,
        *,
        shifted_drafts: tuple[Draft, ...],
        new_draft: Draft,
        idempotency_key: str,
        version: DraftVersion,
        snapshot: SourceSnapshot,
        blocks: tuple[SourceBlock, ...],
        receipt: WritingAcceptReceipt,
    ) -> None: ...

    def get_writing_accept_receipt(
        self, project_id: str, idempotency_key: str
    ) -> WritingAcceptReceipt | None: ...

    def get_version(self, version_id: str) -> DraftVersion | None: ...

    def get_snapshot(self, snapshot_id: str) -> SourceSnapshot | None: ...

    def get_blocks(self, snapshot_id: str) -> tuple[SourceBlock, ...]: ...

    def record_source_ref(self, source_ref: SourceRef) -> None: ...

    def get_source_ref(self, source_ref_id: str) -> SourceRef | None: ...

    def source_refs_by_ids(
        self, project_id: str, source_ref_ids: tuple[str, ...],
    ) -> tuple[SourceRef, ...]: ...

    def snapshot_draft_ids(
        self, project_id: str, snapshot_ids: tuple[str, ...],
    ) -> dict[str, str]: ...

    def list_source_refs(
        self, *, project_id: str, snapshot_id: str
    ) -> tuple[SourceRef, ...]: ...
