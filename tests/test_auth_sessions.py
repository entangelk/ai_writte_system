"""SessionService with the in-memory repository and injected clock/token."""

import hashlib
import os
import unittest
import unittest.mock
from datetime import UTC, datetime, timedelta

from services.application.app.auth.models import Session
from services.application.app.auth.sessions import (
    InMemorySessionRepository, SessionService, hash_token,
    hash_token_legacy_sha256,
)

_T0 = datetime(2026, 7, 27, 12, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _service(repo=None, *, clock=None, tokens=("tok-1", "tok-2", "tok-3")):
    it = iter(tokens)
    return SessionService(
        repo or InMemorySessionRepository(),
        ttl=timedelta(hours=1),
        clock=clock or _Clock(_T0),
        token_factory=lambda: next(it),
    )


class SessionServiceTest(unittest.TestCase):
    def test_stores_only_the_hash_not_the_raw_token(self) -> None:
        repo = InMemorySessionRepository()
        raw, session = _service(repo).create_session(user_id="user:1")
        self.assertEqual(raw, "tok-1")
        self.assertEqual(session.token_hash, hash_token("tok-1"))
        self.assertNotEqual(session.token_hash, raw)
        # What is persisted is keyed by the hash, and the raw token is not in it.
        self.assertIsNotNone(repo.get(hash_token("tok-1")))
        self.assertIsNone(repo.get("tok-1"))

    def test_resolve_valid_then_expired_two_directional(self) -> None:
        repo = InMemorySessionRepository()
        clock = _Clock(_T0)
        service = _service(repo, clock=clock)
        raw, _ = service.create_session(user_id="user:1")
        # under-strict: a live session must resolve to its user.
        resolved = service.resolve(raw)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.user_id, "user:1")
        # over-strict: once past expires_at the same token must stop resolving,
        # even though the store still holds the row.
        clock.now = _T0 + timedelta(hours=1, seconds=1)
        self.assertIsNone(service.resolve(raw))
        self.assertIsNotNone(repo.get(hash_token(raw)))  # row still present

    def test_resolve_boundary_exactly_at_expiry_is_expired(self) -> None:
        repo = InMemorySessionRepository()
        clock = _Clock(_T0)
        service = _service(repo, clock=clock)
        raw, session = service.create_session(user_id="user:1")
        clock.now = session.expires_at  # expires_at <= now → expired
        self.assertIsNone(service.resolve(raw))

    def test_resolve_unknown_token_returns_none(self) -> None:
        self.assertIsNone(_service().resolve("never-issued"))

    def test_revoke_makes_session_unresolvable(self) -> None:
        repo = InMemorySessionRepository()
        service = _service(repo)
        raw, _ = service.create_session(user_id="user:1")
        service.revoke(raw)
        self.assertIsNone(service.resolve(raw))

    def test_revoke_all_for_user_only_targets_that_user(self) -> None:
        repo = InMemorySessionRepository()
        service = _service(repo, tokens=("a", "b", "c"))
        raw_a, _ = service.create_session(user_id="user:1")
        raw_b, _ = service.create_session(user_id="user:1")
        raw_c, _ = service.create_session(user_id="user:2")
        service.revoke_all_for_user("user:1")
        self.assertIsNone(service.resolve(raw_a))
        self.assertIsNone(service.resolve(raw_b))
        self.assertIsNotNone(service.resolve(raw_c))


class DefaultTokenEntropyTest(unittest.TestCase):
    """The default token factory is the one place session security depends on
    randomness: D2 keeps only the hash server-side, so an attacker's only route
    back to a live session is guessing the raw token. Every other test injects a
    fixed token_factory, which would leave a low-entropy default unnoticed."""

    def test_default_tokens_are_unique_and_full_length(self) -> None:
        service = SessionService(InMemorySessionRepository())
        tokens = [service.create_session(user_id="u")[0] for _ in range(50)]
        self.assertEqual(len(set(tokens)), 50)
        for token in tokens:
            # secrets.token_urlsafe(64) = 64 random bytes (512-bit) -> 86 base64url chars.
            # Shortening the default back to 32 bytes (43 chars) or swapping in a counter fails here.
            self.assertGreaterEqual(len(token), 86)


class SessionTokenHashStrengthTest(unittest.TestCase):
    """Locks SHA3-512 session hashing (256-bit quantum preimage/collision margin).

    under-strict: reverting hash_token to SHA-256 fails digest length & value checks.
    over-strict: hashing must stay deterministic on UTF-8 inputs.
    """

    def test_hash_token_uses_sha3_512_not_sha256(self) -> None:
        digest = hash_token("tok-1")
        self.assertEqual(digest, hashlib.sha3_512(b"tok-1").hexdigest())
        self.assertEqual(len(digest), 128)
        self.assertNotEqual(digest, hash_token_legacy_sha256("tok-1"))


class LegacySha256SessionRolloverTest(unittest.TestCase):
    """Graceful 7-day rollover for sessions stored under legacy SHA-256 before upgrade.

    under-strict: dropping legacy fallback breaks live SHA-256 sessions on resolve/revoke.
    over-strict: legacy sessions must still expire at expires_at, newly created
    sessions must write only SHA3-512, and revoking a legacy token must not touch
    unrelated sessions.
    """

    def test_create_session_writes_only_sha3_512_never_legacy_sha256(self) -> None:
        repo = InMemorySessionRepository()
        raw, _ = _service(repo).create_session(user_id="user:1")
        self.assertIsNotNone(repo.get(hash_token(raw)))
        self.assertIsNone(repo.get(hash_token_legacy_sha256(raw)))

    def test_resolve_accepts_live_legacy_sha256_and_rejects_expired_two_directional(
        self,
    ) -> None:
        repo = InMemorySessionRepository()
        clock = _Clock(_T0)
        service = SessionService(repo, ttl=timedelta(days=7), clock=clock)
        repo.insert(Session(
            token_hash=hash_token_legacy_sha256("legacy-tok"),
            user_id="user:legacy",
            created_at=_T0,
            expires_at=_T0 + timedelta(days=7),
        ))
        # under-strict: live legacy session resolves during the 7-day rollover window.
        resolved = service.resolve("legacy-tok")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.user_id, "user:legacy")
        # over-strict: once past expires_at, legacy fallback must also reject.
        clock.now = _T0 + timedelta(days=7, seconds=1)
        self.assertIsNone(service.resolve("legacy-tok"))

    def test_revoke_deletes_legacy_sha256_session_without_touching_others(self) -> None:
        repo = InMemorySessionRepository()
        clock = _Clock(_T0)
        service = SessionService(repo, ttl=timedelta(days=7), clock=clock)
        repo.insert(Session(
            token_hash=hash_token_legacy_sha256("legacy-tok"),
            user_id="user:legacy",
            created_at=_T0,
            expires_at=_T0 + timedelta(days=7),
        ))
        other_raw, _ = service.create_session(user_id="user:new")

        service.revoke("legacy-tok")
        # under-strict: legacy session is gone from store and no longer resolves.
        self.assertIsNone(repo.get(hash_token_legacy_sha256("legacy-tok")))
        self.assertIsNone(service.resolve("legacy-tok"))
        # over-strict: unrelated SHA3-512 session survives.
        self.assertIsNotNone(service.resolve(other_raw))


class SessionTtlEnvGuardTest(unittest.TestCase):
    """``AUTH_SESSION_TTL_HOURS`` 의 기동 거부를 잠그는 셀 (추적 부채 2026-08-08 폐쇄).

    이 계약에는 2026-08-08 뮤테이션 이후로도 셀이 0개였다 — ``raise ValueError``
    를 지워도 아무 테스트가 물지 않았고, 그 순간 잘못된 env 가 조용히 기본 TTL
    로 떨어진다(무한 세션 가능). 승인제 가입 슬라이스가 인증을 만지는 김에
    같이 닫는다(2026-08-22).

    under-strict: 거부를 지우면 1·2번 셀이 실패한다.
    over-strict: 정상 값까지 거부하면(형식 검사 과잉) 3·4번 셀이 실패한다.
    """

    def test_a_negative_ttl_refuses_to_start(self) -> None:
        from services.application.app.main import _default_session_service
        with unittest.mock.patch.dict(
            os.environ, {"AUTH_SESSION_TTL_HOURS": "-24"}
        ):
            with self.assertRaises(ValueError):
                _default_session_service()

    def test_a_zero_ttl_refuses_to_start(self) -> None:
        from services.application.app.main import _default_session_service
        with unittest.mock.patch.dict(os.environ, {"AUTH_SESSION_TTL_HOURS": "0"}):
            with self.assertRaises(ValueError):
                _default_session_service()

    def test_a_positive_ttl_is_honoured(self) -> None:
        from services.application.app.main import _default_session_service
        with unittest.mock.patch.dict(
            os.environ, {"AUTH_SESSION_TTL_HOURS": "2"}
        ):
            service = _default_session_service()
        self.assertEqual(service._ttl, timedelta(hours=2))

    def test_an_unset_ttl_keeps_the_seven_day_default(self) -> None:
        from services.application.app.main import _default_session_service
        env = {
            k: v for k, v in os.environ.items()
            if k != "AUTH_SESSION_TTL_HOURS"
        }
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            service = _default_session_service()
        self.assertEqual(service._ttl, timedelta(days=7))


if __name__ == "__main__":
    unittest.main()
