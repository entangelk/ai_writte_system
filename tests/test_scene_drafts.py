"""다음 장면 자동 생성의 장면 AI 초안 계약 — in-memory (오너 결정 2026-12-02).

오너 결정: 비동기 생성이 "같은 장의 다음 장면 시작"으로 끝나면 서버가 다음 장면을
**자동으로** 열되, 생성문은 version 이 아니라 **초안**(`SceneDraft`)으로 둔다. 그리고
**다음 장면이 이미 있으면 이전 장면에서 다음 장면을 만들 수 없다**.

이 파일이 잠그는 것(양방향):
- 다음 장면이 있으면 `NextSceneExists`(under) — 단 보관된 뒤 장면은 막지 않는다(over).
- 새 장면은 같은 장의 현재 장면 바로 뒤이고 version 이 0 이다(초안은 정본이 아니다).
- 같은 request_id 의 재실행은 장면을 하나만 연다(재차지된 job).
- version 이 생기면 초안은 더는 보이지 않는다(저장본 우선).
- Scene purge · project purge 에 초안 고아가 남지 않는다.
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from services.application.app.core_sot.service import (
    CoreSotService,
    InMemoryCoreSotRepository,
    NextSceneExists,
)


class _Clock:
    def __init__(self) -> None:
        self._tick = 0

    def __call__(self) -> datetime:
        self._tick += 1
        return datetime(2026, 12, 2, 12, 0, self._tick, tzinfo=UTC)


def _setup():
    repo = InMemoryCoreSotRepository()
    service = CoreSotService(repo, clock=_Clock())
    project = service.create_project(name="Novel")
    chapter = service.create_chapter(project_id=project.id, title="Chapter 1")
    scene = service.create_scene(
        project_id=project.id, chapter_id=chapter.id, title="Scene 1")
    return service, repo, project, chapter, scene


def _open(service, project, scene, *, request_id="req-1", body="생성문"):
    return service.open_next_scene_draft(
        project_id=project.id, current_draft_id=scene.id,
        title="Scene 2", body=body, request_id=request_id)


class HasNextSceneTest(unittest.TestCase):
    def test_last_scene_has_no_next_scene(self):
        service, _repo, project, _chapter, scene = _setup()
        self.assertFalse(
            service.has_next_scene(project_id=project.id, draft_id=scene.id))

    def test_an_active_following_scene_counts_as_next(self):
        service, _repo, project, chapter, scene = _setup()
        service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Scene 2")
        self.assertTrue(
            service.has_next_scene(project_id=project.id, draft_id=scene.id))

    def test_an_archived_following_scene_does_not_block(self):
        # over-strict guard: 보관된 장면까지 세면 사용자가 풀 길이 없다.
        service, _repo, project, chapter, scene = _setup()
        follower = service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Old")
        service.archive_draft(project_id=project.id, draft_id=follower.id)
        self.assertFalse(
            service.has_next_scene(project_id=project.id, draft_id=scene.id))

    def test_a_scene_in_another_chapter_does_not_count(self):
        # 장 마지막 장면 다음은 다음 장이 아니다(D6=A: 같은 장 안에서만).
        service, _repo, project, _chapter, scene = _setup()
        other = service.create_chapter(project_id=project.id, title="Chapter 2")
        service.create_scene(
            project_id=project.id, chapter_id=other.id, title="Ch2 Scene 1")
        self.assertFalse(
            service.has_next_scene(project_id=project.id, draft_id=scene.id))


class OpenNextSceneDraftTest(unittest.TestCase):
    def test_opens_the_scene_right_after_with_the_text_as_a_draft_not_a_version(self):
        service, repo, project, chapter, scene = _setup()

        opened = _open(service, project, scene, body="새 장면 본문")

        self.assertEqual(opened.chapter_id, chapter.id)
        self.assertEqual(opened.position, scene.position + 1)
        self.assertEqual(opened.title, "Scene 2")
        self.assertEqual(repo.version_count(opened.id), 0)
        scene_draft = service.get_scene_draft(
            project_id=project.id, draft_id=opened.id)
        assert scene_draft is not None
        self.assertEqual(scene_draft.body, "새 장면 본문")
        self.assertEqual(scene_draft.source_request_id, "req-1")

    def test_refuses_when_an_active_next_scene_exists(self):
        service, _repo, project, chapter, scene = _setup()
        service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Scene 2")

        with self.assertRaises(NextSceneExists):
            _open(service, project, scene)
        self.assertEqual(
            len(service.list_scenes(project_id=project.id, chapter_id=chapter.id)), 2)

    def test_archived_followers_are_pushed_behind_the_new_scene(self):
        service, _repo, project, chapter, scene = _setup()
        follower = service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Old")
        service.archive_draft(project_id=project.id, draft_id=follower.id)

        opened = _open(service, project, scene)

        order = [s.id for s in service.list_scenes(
            project_id=project.id, chapter_id=chapter.id)]
        self.assertEqual(order, [scene.id, opened.id, follower.id])

    def test_same_request_reopens_the_same_scene_and_refreshes_its_text(self):
        service, _repo, project, chapter, scene = _setup()
        first = _open(service, project, scene, body="첫 시도")

        again = _open(service, project, scene, body="재차지 시도")

        self.assertEqual(again.id, first.id)
        self.assertEqual(
            len(service.list_scenes(project_id=project.id, chapter_id=chapter.id)), 2)
        scene_draft = service.get_scene_draft(
            project_id=project.id, draft_id=first.id)
        assert scene_draft is not None
        self.assertEqual(scene_draft.body, "재차지 시도")

    def test_a_different_request_after_opening_is_refused(self):
        # 자동으로 열린 장면이 곧 "다음 장면"이다 — 두 번째 생성은 막힌다.
        service, _repo, project, _chapter, scene = _setup()
        _open(service, project, scene, request_id="req-1")
        with self.assertRaises(NextSceneExists):
            _open(service, project, scene, request_id="req-2")

    def test_a_saved_version_hides_the_draft(self):
        service, _repo, project, _chapter, scene = _setup()
        opened = _open(service, project, scene)

        service.save_draft(
            project_id=project.id, draft_id=opened.id,
            raw_text="사용자가 고친 본문", idempotency_key="save-1")

        self.assertIsNone(
            service.get_scene_draft(project_id=project.id, draft_id=opened.id))


class SceneDraftPurgeTest(unittest.TestCase):
    def test_scene_purge_removes_its_draft(self):
        service, repo, project, _chapter, scene = _setup()
        opened = _open(service, project, scene)
        service.archive_draft(project_id=project.id, draft_id=opened.id)

        service.purge_draft(project_id=project.id, draft_id=opened.id)

        self.assertEqual(repo.scene_drafts, {})

    def test_project_purge_removes_every_draft(self):
        service, repo, project, _chapter, scene = _setup()
        _open(service, project, scene)
        service.archive_project(project_id=project.id)

        service.purge_project(project_id=project.id)

        self.assertEqual(repo.scene_drafts, {})


if __name__ == "__main__":
    unittest.main()
