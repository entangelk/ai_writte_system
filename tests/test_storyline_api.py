import pytest

from services.application.app.analysis.identity_groups import (
    CandidateIdentityGroupService,
    IdentityRelationVerdict,
    InMemoryCandidateIdentityGroupRepository,
)
from services.application.app.analysis.identity_judging import RESOLUTION_LINK_SOURCE
from services.application.app.analysis.models import (
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisProvenance,
)
from services.application.app.analysis.service import AnalysisService, InMemoryAnalysisRepository
from services.application.app.core_sot.service import CoreSotService, InMemoryCoreSotRepository
from services.application.app.main import create_app
from services.application.app.memory.service import InMemoryMemoryRepository, MemoryService
from tests.auth_support import AuthenticatedTestClient, TEST_USER


class Storyline:
    def __init__(self):
        self.core = CoreSotService(InMemoryCoreSotRepository())
        self.analysis = AnalysisService(InMemoryAnalysisRepository())
        self.groups = CandidateIdentityGroupService(InMemoryCandidateIdentityGroupRepository())
        self.memory = MemoryService(InMemoryMemoryRepository())
        self.client = AuthenticatedTestClient(create_app(
            service=self.core, analysis_service=self.analysis,
            memory_service=self.memory, identity_group_service=self.groups,
        ))
        self.project = self.core.create_project(name="Novel", owner_id=TEST_USER.id).id

    def scene(self, chapter_id):
        scene = self.core.create_scene(project_id=self.project, chapter_id=chapter_id, title="Scene")
        saved = self.core.save_draft(
            project_id=self.project, draft_id=scene.id, raw_text="First then second.",
            idempotency_key="save",
        )
        return scene, saved.snapshot.id

    def ref(self, snapshot, start=0):
        return self.core.create_source_ref(
            project_id=self.project, snapshot_id=snapshot, start_offset=start, end_offset=start + 4,
        ).id

    def candidate(self, snapshot, refs, payload):
        kind = {
            "event": AnalysisCandidateType.EVENT_OBSERVATION,
            "question": AnalysisCandidateType.OPEN_QUESTION_OBSERVATION,
            "name": AnalysisCandidateType.CHARACTER_OBSERVATION,
        }[next(iter(payload))]
        key = str(payload)
        job = self.analysis.create_job(project_id=self.project, snapshot_id=snapshot, idempotency_key=key).job
        task = self.analysis.create_task(project_id=self.project, job_id=job.id, candidate_type=kind)
        return self.analysis.record_candidate(
            project_id=self.project, task_id=task.id, logical_key=key,
            candidate_type=kind, action=AnalysisCandidateAction.CREATE,
            provenance=AnalysisProvenance.SOURCE_OBSERVED, confidence=0.8,
            payload=payload, source_ref_ids=refs,
        ).candidate

    def promote(self, candidate):
        response = self.client.post(f"/projects/{self.project}/analysis/candidates/{candidate.id}/promote")
        assert response.status_code == 200, response.text
        return response.json()["memory"]["id"]

    def rows(self):
        response = self.client.get(f"/projects/{self.project}/storyline")
        assert response.status_code == 200, response.text
        return response.json()["entries"]


def test_storyline_sorts_approved_entries_and_keeps_unplaced_evidence():
    """Exclude pending, historical and unrelated entries while preserving approved unplaced ones."""
    story = Storyline()
    first = story.core.create_chapter(project_id=story.project, title="Opening")
    second = story.core.create_chapter(project_id=story.project, title="Return")
    _, late = story.scene(second.id)
    early_scene, early = story.scene(first.id)
    later = story.promote(story.candidate(late, (story.ref(late),), {"event": "Later"}))
    early_ref = story.ref(early)
    story.promote(story.candidate(early, (early_ref,), {"event": "Earlier"}))
    story.promote(story.candidate(early, (story.ref(early, 10),), {"question": "Why?"}))
    story.promote(story.candidate(early, ("missing",), {"event": "Unplaced"}))
    story.promote(story.candidate(early, (early_ref,), {"name": "Mina", "observation": "Afraid"}))
    story.candidate(early, (early_ref,), {"event": "Pending"})
    response = story.client.put(f"/projects/{story.project}/memory/{later}", json={
        "base_version": 1, "idempotency_key": "edit", "payload": {"event": "Revised"},
    })
    assert response.status_code == 200, response.text

    rows = story.rows()
    assert [row["text"] for row in rows] == ["Earlier", "Why?", "Revised", "Unplaced"]
    assert rows[0]["origin"]["draft_id"] == early_scene.id
    assert rows[0]["origin"]["source_ref_id"] == early_ref
    assert rows[-1]["origin"] is None
    assert rows[1]["answer"] is None and rows[1]["resolution"] is None
    story.core.archive_project(project_id=story.project)
    assert story.rows() == rows


@pytest.mark.parametrize("same_chapter", [True, False])
def test_storyline_requires_approved_resolution_evidence_and_calculates_gap(same_chapter):
    """Pending links stay unplaced. Approved pairs show zero, positive or reordered gaps."""
    story = Storyline()
    chapter = story.core.create_chapter(project_id=story.project, title="Opening")
    _, opening = story.scene(chapter.id)
    return_chapter = chapter if same_chapter else story.core.create_chapter(
        project_id=story.project, title="Return",
    )
    _, closing = story.scene(return_chapter.id)
    origin_ref, resolution_ref = story.ref(opening), story.ref(closing)
    question = story.candidate(opening, (origin_ref,), {"question": "Who?", "horizon": "long"})
    answer = story.candidate(closing, (resolution_ref,), {"question": "Who?", "answer": "Mina"})
    story.groups.record_relation(
        project_id=story.project, candidate_type=question.candidate_type,
        left_candidate_id=question.id, right_candidate_id=answer.id,
        verdict=IdentityRelationVerdict.SAME, rationale="Answer", source=RESOLUTION_LINK_SOURCE,
    )
    canonical = story.candidate(
        closing, (resolution_ref, origin_ref), {"question": "Who?", "answer": "Mina", "horizon": "short"},
    )
    story.promote(canonical)
    (before,) = story.rows()
    assert before["resolution"] is None and before["chapter_gap"] is None

    for candidate in (question, answer):
        story.analysis.transition_candidate(
            project_id=story.project, candidate_id=candidate.id, target=AnalysisCandidateStatus.CONFIRMED,
        )
    (after,) = story.rows()
    assert after["origin"]["source_ref_id"] == origin_ref
    assert after["resolution"]["source_ref_id"] == resolution_ref
    assert after["chapter_gap"] == (0 if same_chapter else 1)
    if not same_chapter:
        story.core.reorder_chapters(project_id=story.project, ordered_chapter_ids=(return_chapter.id, chapter.id))
        (reordered,) = story.rows()
        assert reordered["chapter_gap"] == -1
