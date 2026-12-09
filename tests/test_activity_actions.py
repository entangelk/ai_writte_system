"""Phase 9 Slice 9.0 전수 가드 — mutating 경로가 분류 없이 열리지 못한다 (A2=B·A7=A).

오너 결정 2026-08-09. 선례는 `test_billable_actions.py`(유료 분류)·
`test_compose_exposure.py`(포트 분류)이고 형태도 같다 — **표가 정본이고 가드가 강제**다.

**왜 41 전수인가**(A2 확정 조건 ①). 오너가 B 를 고른 것은 범위 판단이지 C 의 각하가
아니다. 기록하지 않는 21 경로까지 **사유와 함께** 등재돼야 "빠진 것"과 "일부러 뺀 것"이
구분되고, **C 로 넓히는 일이 `ai_request` 행의 값을 바꾸는 것**으로 끝난다.

**양방향으로 문다**:

- under-strict — 새 mutating route 를 분류 없이 열면 실패한다. 기록하기로 한 경로에서
  `activity.record(` 를 빼도 실패한다.
- over-strict — 기록하지 않기로 한 경로에 기록을 넣으면 실패한다(A8=A: AI 요청을
  세 번째로 복제하는 것이 정확히 그 형태다). 오타·삭제된 경로가 표에 남아도 실패한다.
"""

from __future__ import annotations

import inspect
import re
import unittest
from pathlib import Path

from fastapi.routing import APIRoute

from services.application.app.activity import actions as actions_module
from services.application.app.activity.actions import (
    ACTIVITY_ACTIONS,
    CLASSIFIED_OPERATIONS,
    EXCLUDED_BY_OPERATION,
    LOGGED_OPERATIONS,
)
from services.application.app.main import create_app
from services.application.app.routers.drafts import complete_draft_finalization

_MUTATING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})

#: 기록 호출의 표식. 배선이 이 이름을 쓰지 않으면 가드가 못 본다.
_RECORD_CALL = "activity.record("


def _mutating_routes(app) -> dict[tuple[str, str], str]:
    """``(path, method)`` → endpoint 소스. route-driven 이라 파일 배치와 무관하다."""
    bodies: dict[tuple[str, str], str] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        try:
            source = inspect.getsource(route.endpoint)
        except (OSError, TypeError):  # pragma: no cover
            source = ""
        for method in route.methods:
            if method in _MUTATING_METHODS:
                bodies[(route.path, method.lower())] = source
    return bodies


#: 기록이 route 가 아니라 **워커 실행부**에 있는 경로(2026-12-04 그룹 승인 비동기
#: 잡). route 는 202 로 접수만 하고, 패스가 끝난 뒤 워커가 같은 리터럴로 1행을
#: 남긴다. 가드는 그 실행부 소스를 route 본문에 덧붙여 같은 두 방향으로 문다.
_RECORDED_BY_WORKER: dict[tuple[str, str], Path] = {
    ("/projects/{project_id}/analysis/review-inbox/groups/{group_id}/approve",
     "post"): Path(actions_module.__file__).resolve().parents[1]
    / "analysis" / "identity_group_approval_runner.py",
}


class ActivityActionClassificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.routes = _mutating_routes(create_app())
        for operation, worker in _RECORDED_BY_WORKER.items():
            cls.routes[operation] += worker.read_text(encoding="utf-8")
        finalize = ("/projects/{project_id}/drafts/{draft_id}/finalize", "post")
        if "complete_draft_finalization(" in cls.routes[finalize]:
            cls.routes[finalize] += inspect.getsource(complete_draft_finalization)

    def test_every_mutating_operation_is_classified(self) -> None:
        """새 mutating route 는 `logged` 또는 `excluded(사유)` 로 등재돼야 한다."""
        unclassified = sorted(set(self.routes) - CLASSIFIED_OPERATIONS)
        self.assertEqual(
            unclassified, [],
            "분류되지 않은 mutating operation 이 있다 — activity/actions.py 의 "
            "ACTIVITY_ACTIONS(기록) 또는 EXCLUDED_OPERATIONS(사유와 함께) 에 넣는다",
        )

    def test_the_table_names_no_operation_that_does_not_exist(self) -> None:
        """over-strict — 오타·삭제된 경로가 표에 남으면 실패한다."""
        stale = sorted(CLASSIFIED_OPERATIONS - set(self.routes))
        self.assertEqual(stale, [], "표에만 있고 앱에는 없는 경로")

    def test_the_logged_set_is_the_owner_approved_canonical_scope(self) -> None:
        """A2=B — 정본 변경 **11** + 검토 결정 12(2026-09-30 기준 전체 30).

        착수 결정은 19 였고, 2026-08-09 에 오너가 `writing/accept`(정본 draft
        version 저장)를 더해 **20** 이 됐다. 원고 하드 삭제 슬라이스(2026-08-28
        오너 결정)가 `draft_purged` 를 더해 **21** 이 됐다. SoT v1.8.9의
        Chapter 계층 정본 변경 셋(생성·보관·파기·장 순서·장면 순서) 5개가 더해지고,
        평면 `draft-order` 1개가 제거되어 **25**다. 장면 메모 Slice 2(2026-08-31,
        D4=A)가 `scene_note_saved` 를 더해 26, final-save가 `draft_finalized`를 더해
        **27** 이다 — 메모는 원고 정본이 아니지만
        사용자가 **명시적으로 저장**한 것이라 A2=B 의 기준에 그대로 걸린다.
        정체성 그룹 Slice 4(2026-09-04, 브리프 A안)가 그룹 거절
        `identity_group_rejected` 를 더해 **28** 이다(검토 결정 10).
        정본 기억 수동 수정(2026-10-06, 오너 결정 B안)이 `canonical_memory_edited`
        를 더해 **31** 이다(검토 결정 13). 같은 날 병합(A안)이
        `canonical_memory_merged` 를 더해 **32** 가 됐다(검토 결정 14).
        동명이인 태그(2026-12-06, SoT v1.9.11)가 `candidate_homonym_tagged` 를
        더해 **33** 이다(검토 결정 15) — 같은 모양의 그룹 이름 교정(v1.8.78)이
        기록되는 선례를 따랐다.
        회수 예정 편집은 계획을 바꾼 사용자 저장으로 1개를 더해 **34**가 됐다.

        숫자를 셀에 적는 이유는 범위가 **오너 결정**이기 때문이다. 넓히는 것은
        결정이지 리팩터링이 아니므로, 여기서 눈에 띄게 실패해야 한다.
        """
        self.assertEqual(len(LOGGED_OPERATIONS), 34)
        self.assertEqual(len(ACTIVITY_ACTIONS), 34)
        self.assertEqual(
            len({action.action for action in ACTIVITY_ACTIONS}), 34,
            "action 리터럴이 중복이다 — 조회 화면이 두 사건을 구분 못 한다",
        )

    def test_every_ai_request_is_excluded_with_that_reason(self) -> None:
        """★ A2 확장 조건 — C 로 넓히는 일이 "이 행들의 값 바꾸기" 여야 한다.

        AI 요청이 `ai_request` 사유로 **모여** 있어야 그 확장이 한 자리에서 끝난다.
        흩어지거나 사유가 뒤섞이면 다음 사람이 무엇을 뒤집어야 하는지 모른다.
        """
        ai_requests = {
            operation for operation, excluded in EXCLUDED_BY_OPERATION.items()
            if excluded.reason == "ai_request"
        }

        self.assertEqual(len(ai_requests), 14)
        self.assertTrue(all(
            EXCLUDED_BY_OPERATION[operation].note
            for operation in ai_requests
        ), "사유 리터럴만으로는 부족하다 — 왜 뺐는지 한 줄이 함께 간다")

    def test_every_logged_route_actually_records(self) -> None:
        """under-strict — 표에 넣고 배선을 잊으면 실패한다.

        A4=A(격리) 때문에 **배선 누락은 런타임에 아무 소리도 내지 않는다** — 로그가
        비어도 요청은 200 이다. 그래서 이 방향의 가드가 특히 필요하다.
        """
        for operation in sorted(LOGGED_OPERATIONS):
            with self.subTest(operation=operation):
                self.assertIn(
                    _RECORD_CALL, self.routes[operation],
                    f"{operation} 이 활동 로그를 남기지 않는다",
                )

    def test_no_excluded_route_records(self) -> None:
        """over-strict — 기록하지 않기로 한 경로가 기록하면 실패한다.

        A8=A 가 걸린 자리다: AI 요청을 여기에 더하면 같은 사건이 관측·원장·활동 로그
        셋에 살게 되고, 그것은 A2 를 C 로 넓히는 **결정**이지 배선 실수가 아니다.
        """
        for operation in sorted(EXCLUDED_BY_OPERATION):
            with self.subTest(operation=operation):
                self.assertNotIn(
                    _RECORD_CALL, self.routes[operation],
                    f"{operation} 은 기록하지 않기로 분류됐는데 기록한다 — 넓히려면 "
                    "activity/actions.py 의 분류를 먼저 옮긴다(A2 결정)",
                )

    def test_the_recorded_action_literal_matches_the_table(self) -> None:
        """배선이 표와 **같은 리터럴**을 써야 한다.

        표는 정본인데 endpoint 가 다른 이름을 쓰면 조회 화면과 표가 갈라진다.
        `test_billable_actions` 가 같은 이유로 리터럴까지 단정한다.
        """
        for operation in sorted(LOGGED_OPERATIONS):
            with self.subTest(operation=operation):
                from services.application.app.activity.actions import (
                    ACTIVITY_ACTION_BY_OPERATION,
                )
                action = ACTIVITY_ACTION_BY_OPERATION[operation]
                self.assertIn(
                    f'"{action.action}"', self.routes[operation],
                    f"{operation} 이 표의 리터럴 {action.action!r} 을 쓰지 않는다",
                )


class ExcludedOperationCountCommentTest(unittest.TestCase):
    """주석이 말하는 개수가 실제 항목 수와 같은가 (2026-09-07).

    **왜 필요한가 — 아무도 안 보는 수는 반드시 뒤처진다.** 기존 가드는 *등재 여부* 만
    본다(미등재 route 를 실패시킨다). 그래서 `actions.py` 가 *"기록하지 않는 21"* 이라고
    적어 둔 채 실제는 **29** 가 됐고, 절 주석도 `인증 2`(실제 3)·`관리자 4 + 승인 2`
    (실제 11)로 갈라져 있었다 — HANDOFF 미수리 표에 오래 남아 있던 항목이다.

    재는 것은 **주석의 수 ≡ 실제 수**뿐이다. 어느 절에 무엇이 들어가는지는 사람의
    분류이고 이 셀의 관심이 아니다.

    **양방향**: 항목을 더하고 주석을 안 고치면 실패한다(under). 주석만 키워도
    실패한다(over).
    """

    #: `# --- <이름> <수> ...` 절 주석. 수는 그 절에 이어지는 항목의 개수다.
    _SECTION = re.compile(r"^\s*# --- .*?(\d+)\s*(?:\(|-)")
    _ITEM = re.compile(r"^\s*ExcludedOperation\(")

    def setUp(self) -> None:
        source = Path(actions_module.__file__).read_text(encoding="utf-8")
        body = source[source.index("EXCLUDED_OPERATIONS"):]
        self.lines = body[: body.index("\n)")].splitlines()

    def test_the_header_comment_counts_every_excluded_operation(self) -> None:
        source = Path(actions_module.__file__).read_text(encoding="utf-8")
        stated = {int(one) for one in re.findall(r"기록하지 않는 (\d+)", source)}
        self.assertEqual(
            stated, {len(actions_module.EXCLUDED_OPERATIONS)},
            "`기록하지 않는 N` 이라고 적은 자리가 실제 수와 다르거나 서로 어긋난다",
        )

    def test_each_section_comment_counts_its_own_entries(self) -> None:
        sections: list[tuple[str, int, int]] = []
        for line in self.lines:
            header = self._SECTION.match(line)
            if header is not None:
                sections.append((line.strip(), int(header.group(1)), 0))
                continue
            if self._ITEM.match(line) and sections:
                label, stated, seen = sections[-1]
                sections[-1] = (label, stated, seen + 1)

        self.assertGreaterEqual(len(sections), 3, "절 주석을 못 찾았다 — 형식이 바뀌었나")
        for label, stated, seen in sections:
            with self.subTest(section=label):
                self.assertEqual(stated, seen, f"{label!r} 이 {stated} 라는데 실제 {seen}")

    def test_the_sections_together_account_for_every_entry(self) -> None:
        # 절이 통째로 빠지면 위 셀은 조용하다 — 합계가 그 자리를 닫는다.
        counted = sum(1 for line in self.lines if self._ITEM.match(line))
        self.assertEqual(counted, len(actions_module.EXCLUDED_OPERATIONS))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
