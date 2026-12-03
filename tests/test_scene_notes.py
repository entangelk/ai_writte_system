"""장면 메모(Slice 0) 저장·수명 계약 — in-memory.

정본: [`docs/plans/scene-note-decisions.md`](../docs/plans/scene-note-decisions.md)
D1=C+A · D2=A · D3=A · D4=A, 페이즈: `scene-note-implementation-phases.md` Slice 0.

이 slice 가 잠그는 것은 **저장 단위와 파기 수명**뿐이다 — HTTP route·프론트·활동
기록은 다음 slice 다.

- `(project_id, draft_id)` 당 현재 메모 한 건, 명시적 저장이 값을 교체한다(D4=A).
- 빈 본문은 **행 삭제가 아니라 빈 현재값**이다(페이즈 Slice 0 계약).
- 다른 프로젝트의 `draft_id` 는 읽기·쓰기 모두 NotFound(프로젝트 격리).
- 본문 상한은 `SCENE_NOTE_MAX_CHARS`(12000자, 오너 2026-08-31). 당시 근거는 "원고 본문
  상한 4000 의 3배 = 3 장면 분량"이었는데, **원고 상한이 6000(오너 2026-09-08)·8000(오너
  2026-12-03)으로 올라 그 배수는 1.5 가 됐다**. 12000 은 오너가 정한 값 그대로 두었다 — 메모는 프롬프트에
  실리지 않아 이어쓰기-예산 근거를 애초에 물려받지 않았고, 값을 정하는 것은 "여러 장면
  분량의 재료를 담는다"는 쓰임이기 때문이다. 상한을 다시 볼 자리는 여기다.
- archive 는 메모를 파기하지 않는다(읽기 유지, 쓰기는 기존 원고 저장과 같은 409 축).
- Scene purge · Chapter cascade · project purge 에 고아가 남지 않는다.
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from services.application.app.core_sot.models import SceneNote
from services.application.app.core_sot.service import (
    SCENE_NOTE_MAX_CHARS,
    Archived,
    CoreSotService,
    InMemoryCoreSotRepository,
    NotFound,
    SceneNoteTooLong,
)


class _Clock:
    """결정적 시계 — writing/scratch.py 의 clock 주입 관례와 같다."""

    def __init__(self) -> None:
        self._tick = 0

    def __call__(self) -> datetime:
        self._tick += 1
        return datetime(2026, 8, 31, 12, 0, self._tick, tzinfo=UTC)


def _service():
    repo = InMemoryCoreSotRepository()
    return CoreSotService(repo, clock=_Clock()), repo


def _scene(service, *, project_name="Novel", title="Scene 1"):
    project = service.create_project(name=project_name)
    chapter = service.create_chapter(project_id=project.id, title="Chapter 1")
    scene = service.create_scene(
        project_id=project.id, chapter_id=chapter.id, title=title
    )
    return project, chapter, scene


class SceneNoteStorageTest(unittest.TestCase):
    def test_put_creates_the_current_note_and_get_reads_it_back(self):
        service, _repo = _service()
        project, _chapter, scene = _scene(service)

        saved = service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="첫 메모"
        )

        self.assertIsInstance(saved, SceneNote)
        self.assertEqual(saved.project_id, project.id)
        self.assertEqual(saved.draft_id, scene.id)
        self.assertEqual(saved.body, "첫 메모")
        self.assertEqual(
            service.get_scene_note(project_id=project.id, draft_id=scene.id),
            saved,
        )

    def test_missing_note_reads_as_none_not_an_error(self):
        service, _repo = _service()
        project, _chapter, scene = _scene(service)

        self.assertIsNone(
            service.get_scene_note(project_id=project.id, draft_id=scene.id)
        )

    def test_second_put_replaces_the_body_and_advances_updated_at(self):
        """D4=A: 최신 한 값만 보존한다 — 두 번째 저장이 행을 늘리지 않는다."""

        service, _repo = _service()
        project, _chapter, scene = _scene(service)

        first = service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="초안"
        )
        second = service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="고친 메모"
        )

        current = service.get_scene_note(
            project_id=project.id, draft_id=scene.id
        )
        self.assertEqual(current, second)
        self.assertEqual(current.body, "고친 메모")
        self.assertGreater(second.updated_at, first.updated_at)

    def test_empty_body_is_stored_as_an_empty_current_value_not_a_deletion(self):
        """페이즈 Slice 0 계약. 지워지면 '빈 메모'와 '메모 없음'을 구분할 수 없다."""

        service, _repo = _service()
        project, _chapter, scene = _scene(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="쓸 말"
        )

        service.put_scene_note(project_id=project.id, draft_id=scene.id, body="")

        current = service.get_scene_note(
            project_id=project.id, draft_id=scene.id
        )
        self.assertIsNotNone(current)
        self.assertEqual(current.body, "")

    def test_notes_are_per_scene_within_one_project(self):
        service, _repo = _service()
        project, chapter, first = _scene(service)
        second = service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Scene 2"
        )

        service.put_scene_note(
            project_id=project.id, draft_id=first.id, body="1번 메모"
        )
        service.put_scene_note(
            project_id=project.id, draft_id=second.id, body="2번 메모"
        )

        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=first.id
            ).body,
            "1번 메모",
        )
        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=second.id
            ).body,
            "2번 메모",
        )


class SceneNoteBoundaryTest(unittest.TestCase):
    def test_the_owner_approved_body_limit_literal_is_12000_characters(self):
        """SoT v1.8.11·오너 2026-08-31: 12000은 동작 경계와 별도로 핀한다.

        under-strict: 상한값 자체가 바뀌면 이 셀이 문다.
        over-strict: 정확히 12000자는 아래 경계 셀이 계속 허용함을 잰다.
        """

        self.assertEqual(SCENE_NOTE_MAX_CHARS, 12000)

    def test_cross_project_draft_id_is_not_found_for_read_and_write(self):
        service, _repo = _service()
        _mine, _chapter, scene = _scene(service, project_name="Mine")
        other = service.create_project(name="Other")

        with self.assertRaises(NotFound):
            service.put_scene_note(
                project_id=other.id, draft_id=scene.id, body="넘겨보기"
            )
        with self.assertRaises(NotFound):
            service.get_scene_note(project_id=other.id, draft_id=scene.id)

    def test_unknown_project_and_unknown_draft_are_not_found(self):
        service, _repo = _service()
        project, _chapter, scene = _scene(service)

        with self.assertRaises(NotFound):
            service.get_scene_note(project_id="missing", draft_id=scene.id)
        with self.assertRaises(NotFound):
            service.put_scene_note(
                project_id="missing", draft_id=scene.id, body="x"
            )
        with self.assertRaises(NotFound):
            service.get_scene_note(project_id=project.id, draft_id="missing")
        with self.assertRaises(NotFound):
            service.put_scene_note(
                project_id=project.id, draft_id="missing", body="x"
            )

    def test_body_at_the_limit_is_accepted(self):
        """과잉 교정 가드: 상한 '이하'가 거절되면 정확히 상한만큼 쓴 메모를 잃는다."""

        service, _repo = _service()
        project, _chapter, scene = _scene(service)

        body = "가" * SCENE_NOTE_MAX_CHARS
        saved = service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body=body
        )

        self.assertEqual(len(saved.body), SCENE_NOTE_MAX_CHARS)

    def test_body_over_the_limit_is_rejected_and_leaves_the_current_note(self):
        service, _repo = _service()
        project, _chapter, scene = _scene(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="지켜질 메모"
        )

        with self.assertRaises(SceneNoteTooLong):
            service.put_scene_note(
                project_id=project.id,
                draft_id=scene.id,
                body="가" * (SCENE_NOTE_MAX_CHARS + 1),
            )

        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=scene.id
            ).body,
            "지켜질 메모",
        )


class SceneNoteArchiveTest(unittest.TestCase):
    """archive 는 메모를 파기하지 않는다(결정 브리프 Follow-up).

    쓰기 축은 원고 저장과 같은 경계를 쓴다 — archived project/chapter/scene 은
    `Archived`. 읽기는 막지 않는다(SoT "archive 는 read 를 막지 않는다").
    """

    def test_archived_scene_keeps_the_note_readable_but_blocks_writes(self):
        service, _repo = _service()
        project, _chapter, scene = _scene(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="보관 전 메모"
        )

        service.archive_draft(project_id=project.id, draft_id=scene.id)

        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=scene.id
            ).body,
            "보관 전 메모",
        )
        with self.assertRaises(Archived):
            service.put_scene_note(
                project_id=project.id, draft_id=scene.id, body="보관 뒤 메모"
            )

    def test_archived_project_and_chapter_do_not_block_reads(self):
        """읽기-아카이브 축의 나머지 두 면(독립 검증 hardening #1, 2026-08-31).

        직접 셀로 잠긴 것은 scene 보관뿐이었다. 읽기 경로는 project 보관을 보지 않고
        chapter 는 아예 참조하지 않는데, 그 성질이 헬퍼 치환 한 번으로 뒤집힌다
        (읽기를 `_require_active_project_and_draft` 로 바꾸면 여기서 재실패한다).
        """

        service, _repo = _service()
        project, chapter, scene = _scene(service)
        other, _other_chapter, other_scene = _scene(service, project_name="Other")
        service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="장 보관 뒤에도 읽힌다"
        )
        service.put_scene_note(
            project_id=other.id,
            draft_id=other_scene.id,
            body="프로젝트 보관 뒤에도 읽힌다",
        )

        service.archive_chapter(project_id=project.id, chapter_id=chapter.id)
        service.archive_project(project_id=other.id)

        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=scene.id
            ).body,
            "장 보관 뒤에도 읽힌다",
        )
        self.assertEqual(
            service.get_scene_note(
                project_id=other.id, draft_id=other_scene.id
            ).body,
            "프로젝트 보관 뒤에도 읽힌다",
        )

    def test_archived_chapter_and_project_block_writes(self):
        service, _repo = _service()
        project, chapter, scene = _scene(service)
        other_project, _other_chapter, other_scene = _scene(
            service, project_name="Other"
        )

        service.archive_chapter(project_id=project.id, chapter_id=chapter.id)
        with self.assertRaises(Archived):
            service.put_scene_note(
                project_id=project.id, draft_id=scene.id, body="x"
            )

        service.archive_project(project_id=other_project.id)
        with self.assertRaises(Archived):
            service.put_scene_note(
                project_id=other_project.id, draft_id=other_scene.id, body="x"
            )


class SceneNoteListTest(unittest.TestCase):
    """Slice 1 목록·검색 계약 — 순서·서버측 query·보관 포함."""

    def _project_with_notes(self, service):
        project = service.create_project(name="Novel")
        first = service.create_chapter(project_id=project.id, title="1장 만남")
        second = service.create_chapter(project_id=project.id, title="2장 이별")
        scenes = {}
        for chapter, titles in (
            (first, ("여름 골목", "빗속")),
            (second, ("역 앞",)),
        ):
            for title in titles:
                scenes[title] = service.create_scene(
                    project_id=project.id, chapter_id=chapter.id, title=title
                )
        return project, (first, second), scenes

    def test_list_is_ordered_by_chapter_then_scene_position(self):
        """순서의 정본은 **position** 이지 저장 순서도 id 순서도 아니다.

        ★ 장을 뒤집는 것이 이 셀의 핵심이다. 뒤집지 않으면 chapter id 의 사전순이
        position 순과 우연히 같아져, 순서 계산을 저장소 순서로 바꿔도 통과한다
        (변이 S1 이 실증 — 첫 판 셀은 이 방향을 못 잡았다).
        """

        service, _repo = _service()
        project, chapters, scenes = self._project_with_notes(service)
        first, second = chapters
        service.reorder_chapters(
            project_id=project.id,
            ordered_chapter_ids=(second.id, first.id),
        )
        # 저장 순서를 목록 순서와 **반대로** 넣는다 — 저장 순서가 새어 나오면 실패한다.
        for title in ("여름 골목", "빗속", "역 앞"):
            service.put_scene_note(
                project_id=project.id,
                draft_id=scenes[title].id,
                body=f"{title} 메모",
            )

        items = service.list_scene_notes(project_id=project.id)

        self.assertEqual(
            [item.scene.title for item in items],
            ["역 앞", "여름 골목", "빗속"],
        )
        self.assertEqual(
            [item.chapter.title for item in items],
            ["2장 이별", "1장 만남", "1장 만남"],
        )

    def test_scenes_without_a_note_are_not_rows(self):
        service, _repo = _service()
        project, _chapters, scenes = self._project_with_notes(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scenes["빗속"].id, body="하나만"
        )

        items = service.list_scene_notes(project_id=project.id)

        self.assertEqual([item.scene.title for item in items], ["빗속"])

    def test_query_matches_scene_title_and_body_case_insensitively(self):
        service, _repo = _service()
        project, _chapters, scenes = self._project_with_notes(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scenes["여름 골목"].id,
            body="여기엔 없는 말",
        )
        service.put_scene_note(
            project_id=project.id, draft_id=scenes["빗속"].id,
            body="Umbrella 를 놓고 온다",
        )
        service.put_scene_note(
            project_id=project.id, draft_id=scenes["역 앞"].id,
            body="여기도 없는 말",
        )

        by_title = service.list_scene_notes(
            project_id=project.id, query="골목"
        )
        by_body = service.list_scene_notes(
            project_id=project.id, query="UMBRELLA"
        )

        self.assertEqual([i.scene.title for i in by_title], ["여름 골목"])
        self.assertEqual([i.scene.title for i in by_body], ["빗속"])

    def test_query_with_no_match_is_an_empty_list_not_an_error(self):
        service, _repo = _service()
        project, _chapters, scenes = self._project_with_notes(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scenes["빗속"].id, body="본문"
        )

        self.assertEqual(
            service.list_scene_notes(project_id=project.id, query="없는말"), ()
        )

    def test_blank_query_lists_everything(self):
        """검색창을 지우는 동작이 목록을 비우면 안 된다."""

        service, _repo = _service()
        project, _chapters, scenes = self._project_with_notes(service)
        for scene in scenes.values():
            service.put_scene_note(
                project_id=project.id, draft_id=scene.id, body="본문"
            )

        for query in (None, "", "   "):
            with self.subTest(query=query):
                self.assertEqual(
                    len(service.list_scene_notes(
                        project_id=project.id, query=query
                    )),
                    3,
                )

    def test_archived_scene_notes_stay_in_the_list_and_carry_the_flags(self):
        """오너 2026-08-31: 보관해도 목록에 남고 화면이 보관 표시를 한다."""

        service, _repo = _service()
        project, chapters, scenes = self._project_with_notes(service)
        for scene in scenes.values():
            service.put_scene_note(
                project_id=project.id, draft_id=scene.id, body="본문"
            )
        service.archive_draft(
            project_id=project.id, draft_id=scenes["빗속"].id
        )
        service.archive_chapter(
            project_id=project.id, chapter_id=chapters[1].id
        )

        items = service.list_scene_notes(project_id=project.id)

        self.assertEqual(len(items), 3)
        flags = {
            item.scene.title: (item.scene.archived, item.chapter.archived)
            for item in items
        }
        self.assertEqual(flags["여름 골목"], (False, False))
        self.assertEqual(flags["빗속"], (True, False))
        # 장 보관은 자식 Scene 의 archived 를 바꾸지 않는다 — 두 축이 따로 실린다.
        self.assertEqual(flags["역 앞"], (False, True))

    def test_list_is_isolated_to_one_project(self):
        service, _repo = _service()
        mine, _chapters, scenes = self._project_with_notes(service)
        other, _other_chapter, other_scene = _scene(service, project_name="Other")
        service.put_scene_note(
            project_id=mine.id, draft_id=scenes["빗속"].id, body="내 메모"
        )
        service.put_scene_note(
            project_id=other.id, draft_id=other_scene.id, body="남의 메모"
        )

        self.assertEqual(
            [i.note.body for i in service.list_scene_notes(project_id=mine.id)],
            ["내 메모"],
        )
        self.assertEqual(
            [i.note.body for i in service.list_scene_notes(project_id=other.id)],
            ["남의 메모"],
        )

    def test_unknown_project_is_not_found(self):
        service, _repo = _service()

        with self.assertRaises(NotFound):
            service.list_scene_notes(project_id="missing")


class SceneNotePurgeTest(unittest.TestCase):
    """파기 수명 — 고아 0(결정 브리프 Follow-up, D5 '부분 삭제는 조용한 고아')."""

    def test_scene_purge_removes_its_note_and_keeps_the_sibling_scene_note(self):
        service, repo = _service()
        project, chapter, victim = _scene(service)
        sibling = service.create_scene(
            project_id=project.id, chapter_id=chapter.id, title="Scene 2"
        )
        service.put_scene_note(
            project_id=project.id, draft_id=victim.id, body="사라질 메모"
        )
        service.put_scene_note(
            project_id=project.id, draft_id=sibling.id, body="남을 메모"
        )

        service.purge_draft(project_id=project.id, draft_id=victim.id)

        # 저장소를 직접 본다 — service 조회는 draft 소멸이 내는 NotFound 에 가려져
        # **메모 행이 고아로 남아도 통과한다**(변이 M1 이 실증).
        self.assertNotIn(
            (project.id, victim.id),
            repo.scene_notes,
            "파기된 장면의 메모가 고아로 남았다",
        )
        with self.assertRaises(NotFound):
            service.get_scene_note(project_id=project.id, draft_id=victim.id)
        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=sibling.id
            ).body,
            "남을 메모",
        )

    def test_chapter_purge_cascades_to_child_scene_notes_only(self):
        service, repo = _service()
        project, victim_chapter, victim_scene = _scene(service)
        kept_chapter = service.create_chapter(
            project_id=project.id, title="Chapter 2"
        )
        kept_scene = service.create_scene(
            project_id=project.id, chapter_id=kept_chapter.id, title="Scene 2-1"
        )
        service.put_scene_note(
            project_id=project.id, draft_id=victim_scene.id, body="사라질 메모"
        )
        service.put_scene_note(
            project_id=project.id, draft_id=kept_scene.id, body="남을 메모"
        )

        service.archive_chapter(
            project_id=project.id, chapter_id=victim_chapter.id
        )
        service.purge_chapter(
            project_id=project.id, chapter_id=victim_chapter.id
        )

        # 같은 이유로 저장소를 직접 본다(위 M1 주석).
        self.assertNotIn(
            (project.id, victim_scene.id),
            repo.scene_notes,
            "cascade 로 지워진 장면의 메모가 고아로 남았다",
        )
        with self.assertRaises(NotFound):
            service.get_scene_note(
                project_id=project.id, draft_id=victim_scene.id
            )
        self.assertEqual(
            service.get_scene_note(
                project_id=project.id, draft_id=kept_scene.id
            ).body,
            "남을 메모",
        )

    def test_project_purge_removes_notes_and_leaves_another_project_intact(self):
        service, repo = _service()
        victim, _chapter, victim_scene = _scene(service, project_name="Victim")
        kept, _kept_chapter, kept_scene = _scene(service, project_name="Kept")
        service.put_scene_note(
            project_id=victim.id, draft_id=victim_scene.id, body="사라질 메모"
        )
        service.put_scene_note(
            project_id=kept.id, draft_id=kept_scene.id, body="남을 메모"
        )

        service.purge_project(project_id=victim.id)

        self.assertNotIn(
            (victim.id, victim_scene.id),
            repo.scene_notes,
            "파기된 프로젝트의 메모가 고아로 남았다",
        )
        with self.assertRaises(NotFound):
            service.get_scene_note(
                project_id=victim.id, draft_id=victim_scene.id
            )
        self.assertEqual(
            service.get_scene_note(
                project_id=kept.id, draft_id=kept_scene.id
            ).body,
            "남을 메모",
        )

    def test_purge_leaves_no_residue_in_the_repository(self):
        """저장소 잔류 직접 확인 — service 조회는 project/draft 소멸에 가려진다."""

        service, repo = _service()
        project, _chapter, scene = _scene(service)
        service.put_scene_note(
            project_id=project.id, draft_id=scene.id, body="메모"
        )

        service.purge_project(project_id=project.id)

        self.assertEqual(repo.scene_notes, {})


if __name__ == "__main__":
    unittest.main()
