"""Approved events, open questions and the author's resolution plans."""

from collections import defaultdict
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, StrictInt

from ..activity.log import ActivityLogService
from ..analysis.identity_groups import CandidateIdentityGroupService, IdentityRelationVerdict
from ..analysis.identity_judging import RESOLUTION_LINK_SOURCE
from ..analysis.models import AnalysisCandidate, AnalysisCandidateStatus, AnalysisCandidateType
from ..analysis.service import AnalysisService
from ..api.dependencies import _REQUIRE_PROJECT_OWNER, require_authenticated_user
from ..api.errors import _ERRORS_404_409, _ERRORS_404_MIGRATION, _owned
from ..core_sot.service import CoreSotService, DraftOrderIntegrityError, NotFound
from ..memory.models import MemoryEntry, MemoryStatus
from ..memory.service import MemoryError, MemoryNotFound, MemoryService


PlannedChapter = Annotated[StrictInt, Field(ge=1, le=2**53 - 1)]


class StorylineResolutionPlan(BaseModel):
    planned_resolution_chapter: PlannedChapter | None


class StorylineLocation(BaseModel):
    chapter_id: str
    chapter_title: str
    chapter_position: int
    draft_id: str
    scene_title: str
    scene_position: int
    source_ref_id: str
    start_offset: int
    quote: str


class StorylineEntry(BaseModel):
    memory_id: str
    kind: Literal["event", "open_question"]
    text: str
    origin: StorylineLocation | None
    answer: str | None = None
    resolution: StorylineLocation | None = None
    chapter_gap: int | None = None
    planned_resolution_chapter: PlannedChapter | None = None


class StorylineResponse(BaseModel):
    entries: list[StorylineEntry]
    can_edit_resolution_plans: bool


def _position(location: StorylineLocation) -> tuple[int, int, int]:
    return location.chapter_position, location.scene_position, location.start_offset


def _location_order(location: StorylineLocation | None) -> tuple[bool, int, int, int]:
    return (True, 0, 0, 0) if location is None else (False, *_position(location))


def _storyline_locations(
    core_sot: CoreSotService, project_id: str, ref_ids: tuple[str, ...],
) -> dict[str, StorylineLocation]:
    chapters = {chapter.id: chapter for chapter in core_sot.list_chapters(project_id=project_id)}
    scenes = core_sot.list_scenes_by_chapter(project_id=project_id, chapter_ids=tuple(chapters))
    drafts = {draft.id: draft for group in scenes.values() for draft in group}
    locations = {}
    for ref, draft_id in core_sot.source_refs_with_drafts(project_id=project_id, source_ref_ids=ref_ids):
        draft = drafts.get(draft_id)
        if draft is None or draft.chapter_id is None or draft.position is None:
            continue
        chapter = chapters[draft.chapter_id]
        locations[ref.id] = StorylineLocation(
            chapter_id=chapter.id, chapter_title=chapter.title, chapter_position=chapter.position,
            draft_id=draft.id, scene_title=draft.title, scene_position=draft.position,
            source_ref_id=ref.id, start_offset=ref.start_offset, quote=ref.quote,
        )
    return locations


def _resolution_pairs(
    project_id: str, analysis: AnalysisService, identity_groups: CandidateIdentityGroupService,
) -> dict[str, list[tuple[AnalysisCandidate, AnalysisCandidate]]]:
    relations = [relation for relation in identity_groups.list_relations(project_id)
                 if relation.candidate_type is AnalysisCandidateType.OPEN_QUESTION_OBSERVATION
                 and relation.source == RESOLUTION_LINK_SOURCE
                 and relation.verdict is IdentityRelationVerdict.SAME]
    candidate_ids = tuple(dict.fromkeys(
        candidate_id for relation in relations
        for candidate_id in (relation.left_candidate_id, relation.right_candidate_id)
    ))
    approved = {candidate.id: candidate for candidate in analysis.candidates_by_ids(
        project_id=project_id, candidate_ids=candidate_ids,
    ) if candidate.status is AnalysisCandidateStatus.CONFIRMED}
    by_answer_ref: dict[str, list[tuple[AnalysisCandidate, AnalysisCandidate]]] = defaultdict(list)
    for relation in relations:
        question = approved.get(relation.left_candidate_id)
        answer = approved.get(relation.right_candidate_id)
        if question is None or answer is None:
            continue
        # Relation IDs are sorted, so the payload identifies the direction.
        if "answer" in question.payload:
            question, answer = answer, question
        if "answer" in question.payload or "answer" not in answer.payload:
            continue
        for ref_id in answer.source_ref_ids:
            by_answer_ref[ref_id].append((question, answer))
    return by_answer_ref


def _storyline_entry(
    entry: MemoryEntry, locations: dict[str, StorylineLocation],
    pairs: dict[str, list[tuple[AnalysisCandidate, AnalysisCandidate]]],
    planned_chapter: int | None,
) -> StorylineEntry:
    evidence = {ref_id: locations[ref_id] for ref_id in entry.source_ref_ids if ref_id in locations}

    def earliest(ref_ids: tuple[str, ...]) -> StorylineLocation | None:
        return min((evidence[ref_id] for ref_id in ref_ids if ref_id in evidence),
                   key=_position, default=None)

    event = entry.memory_type is AnalysisCandidateType.EVENT_OBSERVATION
    answer = entry.payload.get("answer")
    origin = earliest(entry.source_ref_ids) if answer is None else None
    resolution = None
    if answer is not None:
        matches = []
        for ref_id in entry.source_ref_ids:
            for question, answer_candidate in pairs.get(ref_id, ()):
                if (answer_candidate.payload["answer"] != answer
                        or question.payload["question"] != entry.payload["question"]):
                    continue
                opened = earliest(question.source_ref_ids)
                if opened is None:
                    continue
                closed = earliest(answer_candidate.source_ref_ids)
                matches.append((opened, closed))
        origin, resolution = min(matches, key=lambda pair: (
            _location_order(pair[0]), _location_order(pair[1]),
        ), default=(None, None))

    return StorylineEntry(
        memory_id=entry.id, kind="event" if event else "open_question",
        text=entry.payload["event" if event else "question"], origin=origin,
        answer=answer, resolution=resolution,
        planned_resolution_chapter=planned_chapter,
        chapter_gap=(resolution.chapter_position - origin.chapter_position
                     if origin is not None and resolution is not None else None),
    )


def register_storyline(
    app: FastAPI, *, core_sot: CoreSotService, memory: MemoryService,
    analysis: AnalysisService, identity_groups: CandidateIdentityGroupService, activity: ActivityLogService,
) -> None:
    @app.get("/projects/{project_id}/storyline", responses=_owned(_ERRORS_404_MIGRATION),
             dependencies=_REQUIRE_PROJECT_OWNER)
    def get_storyline(project_id: str, current=Depends(require_authenticated_user)) -> StorylineResponse:
        try:
            project = core_sot.get_project(project_id=project_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        editable = not project.archived and project.owner_id == current.id

        history = memory.list_memories(project_id=project_id)
        memories = [entry for entry in history
                    if entry.status is MemoryStatus.CANONICAL and entry.memory_type in (
                        AnalysisCandidateType.EVENT_OBSERVATION,
                        AnalysisCandidateType.OPEN_QUESTION_OBSERVATION,
                    )]
        if not memories:
            return StorylineResponse(entries=[], can_edit_resolution_plans=editable)
        ref_ids = tuple(dict.fromkeys(ref_id for entry in memories for ref_id in entry.source_ref_ids))
        try:
            locations = _storyline_locations(core_sot, project_id, ref_ids)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except DraftOrderIntegrityError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        pairs = (_resolution_pairs(project_id, analysis, identity_groups)
                 if any("answer" in entry.payload for entry in memories) else {})

        plans = memory.planned_resolutions(project_id=project_id, memories=history)
        entries = [_storyline_entry(entry, locations, pairs, plans.get(entry.id)) for entry in memories]
        entries.sort(key=lambda entry: (_location_order(entry.origin), entry.memory_id))
        return StorylineResponse(entries=entries, can_edit_resolution_plans=editable)

    @app.put("/projects/{project_id}/storyline/{memory_id}/resolution-plan",
             responses=_owned(_ERRORS_404_409), dependencies=_REQUIRE_PROJECT_OWNER)
    def put_storyline_resolution_plan(
        project_id: str, memory_id: str, body: StorylineResolutionPlan,
        current=Depends(require_authenticated_user),
    ) -> StorylineResolutionPlan:
        try:
            project = core_sot.get_project(project_id=project_id)
            if project.archived:
                raise HTTPException(status_code=409, detail="project is archived")
            changed = memory.put_planned_resolution(
                project_id=project_id, memory_id=memory_id,
                chapter=body.planned_resolution_chapter,
            )
        except (NotFound, MemoryNotFound) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except MemoryError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if changed:
            chapter = body.planned_resolution_chapter
            activity.record(
                project_id=project_id, actor_user_id=current.id,
                action="storyline_resolution_plan_changed", target_type="memory", target_id=memory_id,
                after=f"{chapter}화" if chapter is not None else "회수 예정 삭제",
            )
        return body
