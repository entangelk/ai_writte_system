"""Exercises the real Argon2id primitive directly (kept out of the service tests
so those stay fast with a fake hasher)."""

import unittest

from services.application.app.auth.password import (
    ARGON2_MEMORY_COST_KIB, ARGON2_PARALLELISM, ARGON2_TIME_COST,
    Argon2PasswordHasher,
)
from services.application.app.auth.users import InMemoryUserRepository, UserService


class Argon2PasswordHasherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hasher = Argon2PasswordHasher()

    def test_hash_is_not_plaintext_and_is_argon2id(self) -> None:
        digest = self.hasher.hash("s3cret-pw")
        self.assertNotIn("s3cret-pw", digest)
        # Locks the variant and explicit parameters: a library default drift fails here.
        self.assertTrue(
            digest.startswith(
                f"$argon2id$v=19$m={ARGON2_MEMORY_COST_KIB},"
                f"t={ARGON2_TIME_COST},p={ARGON2_PARALLELISM}$"
            )
        )

    def test_verify_two_directional(self) -> None:
        digest = self.hasher.hash("s3cret-pw")
        # under-strict: if hashing/verify silently broke, the correct password
        # would stop verifying and this fails.
        self.assertTrue(self.hasher.verify(digest, "s3cret-pw"))
        # over-strict: if verify degenerated to "always true", a wrong password
        # would be accepted and this fails.
        self.assertFalse(self.hasher.verify(digest, "wrong-pw"))

    def test_same_password_hashes_differ_salted(self) -> None:
        self.assertNotEqual(self.hasher.hash("pw"), self.hasher.hash("pw"))

    def test_malformed_stored_hash_is_nonmatch_not_error(self) -> None:
        self.assertFalse(self.hasher.verify("not-a-real-hash", "pw"))
        self.assertFalse(self.hasher.needs_rehash("not-a-real-hash"))

    def test_needs_rehash_two_directional(self) -> None:
        weaker = Argon2PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
        old_digest = weaker.hash("s3cret-pw")
        current_digest = self.hasher.hash("s3cret-pw")
        # under-strict: a weaker hash must be flagged for rehash.
        self.assertTrue(self.hasher.needs_rehash(old_digest))
        # over-strict: a hash matching current pinned params must not rehash.
        self.assertFalse(self.hasher.needs_rehash(current_digest))


class AuthenticateAutoRehashTest(unittest.TestCase):
    """Transparent Argon2id upgrade on successful login.

    under-strict: an active user holding a weaker hash must be rehashed on login.
    over-strict: a forced-password-change user (must_change_password=True) must
    NOT be rehashed (preserving the one-time password gate), and a wrong password
    must never trigger a rehash.
    """

    def test_authenticate_rehashes_weaker_active_user_without_breaking_forced_change(
        self,
    ) -> None:
        class _UpgradingFakeHasher:
            def __init__(self) -> None:
                self.hash_calls = 0

            def hash(self, password: str) -> str:
                self.hash_calls += 1
                return f"v2:{password}"

            def verify(self, stored_hash: str, password: str) -> bool:
                return stored_hash in {f"v1:{password}", f"v2:{password}"}

            def needs_rehash(self, stored_hash: str) -> bool:
                return stored_hash.startswith("v1:")

        repo = InMemoryUserRepository()
        hasher = _UpgradingFakeHasher()
        service = UserService(repo, hasher=hasher)

        # Active normal user with a legacy v1 hash.
        normal = service.create_user(username="alice", password="strong-password-1")
        service.change_password(user_id=normal.id, new_password="strong-password-1")
        repo.set_password(normal.id, password_hash="v1:strong-password-1")

        # Forced-change user (must_change_password=True) with a legacy v1 hash.
        forced = service.create_user(
            username="bob", password="temp-password-1", must_change_password=True
        )
        from dataclasses import replace
        repo.replace(replace(forced, password_hash="v1:temp-password-1"))

        # Wrong password must not rehash.
        self.assertIsNone(service.authenticate(username="alice", password="wrong"))
        self.assertEqual(repo.get_by_id(normal.id).password_hash, "v1:strong-password-1")

        # under-strict: valid login upgrades active normal user to v2.
        authed_alice = service.authenticate(
            username="alice", password="strong-password-1"
        )
        self.assertIsNotNone(authed_alice)
        self.assertEqual(authed_alice.password_hash, "v2:strong-password-1")
        self.assertEqual(repo.get_by_id(normal.id).password_hash, "v2:strong-password-1")

        # over-strict: forced-change user keeps must_change_password=True and v1 hash.
        authed_bob = service.authenticate(username="bob", password="temp-password-1")
        self.assertIsNotNone(authed_bob)
        self.assertTrue(authed_bob.must_change_password)
        self.assertEqual(repo.get_by_id(forced.id).password_hash, "v1:temp-password-1")


if __name__ == "__main__":
    unittest.main()
