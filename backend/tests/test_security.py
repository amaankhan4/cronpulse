import base64
import hashlib
import uuid

from pydantic import SecretStr

from app.core.security import (
    create_csrf_token,
    generate_heartbeat_token,
    generate_password_reset_token,
    generate_session_token,
    hash_heartbeat_token,
    hash_password,
    hash_password_reset_token,
    hash_session_token,
    password_needs_rehash,
    rate_limit_key,
    verify_csrf_token,
    verify_dummy_password,
    verify_password,
)

SECRET = SecretStr("test-only-secret-key-with-at-least-32-characters")
PASSWORD = "correct horse battery staple"


def test_password_hash_is_argon2id_and_verifies() -> None:
    password_hash = hash_password(PASSWORD)

    assert password_hash.startswith("$argon2id$")
    assert verify_password(password_hash, PASSWORD) is True
    assert verify_password(password_hash, "incorrect password") is False
    assert password_needs_rehash(password_hash) is False


def test_dummy_password_verification_does_not_raise() -> None:
    verify_dummy_password("any password")
    verify_dummy_password("")


def test_session_tokens_are_random_and_stored_as_sha256_hashes() -> None:
    first = generate_session_token()
    second = generate_session_token()
    digest = hash_session_token(first)

    assert first != second
    assert len(first) >= 43
    assert len(digest) == 32
    assert digest != first.encode()
    assert digest == hash_session_token(first)


def test_heartbeat_tokens_are_random_prefixed_and_hashed_with_sha256() -> None:
    first = generate_heartbeat_token()
    second = generate_heartbeat_token()
    digest = hash_heartbeat_token(first)
    encoded_secret = first.removeprefix("cp_hb_")
    decoded = base64.urlsafe_b64decode(encoded_secret + "=" * (-len(encoded_secret) % 4))

    assert first.startswith("cp_hb_")
    assert first != second
    assert len(decoded) == 32
    assert len(digest) == 32
    assert digest == hashlib.sha256(first.encode("utf-8")).digest()
    assert digest != first.encode("utf-8")
    assert digest != hash_heartbeat_token(second)


def test_password_reset_tokens_are_random_prefixed_and_hashed_with_sha256() -> None:
    first = generate_password_reset_token()
    second = generate_password_reset_token()
    digest = hash_password_reset_token(first)
    encoded_secret = first.removeprefix("cp_pw_")
    decoded = base64.urlsafe_b64decode(encoded_secret + "=" * (-len(encoded_secret) % 4))

    assert first.startswith("cp_pw_")
    assert first != second
    assert len(decoded) == 32
    assert len(digest) == 32
    assert digest == hashlib.sha256(first.encode("utf-8")).digest()
    assert digest != first.encode("utf-8")
    assert digest != hash_password_reset_token(second)
    assert hash_password_reset_token(first) == digest


def test_csrf_token_is_bound_to_session_and_detects_tampering() -> None:
    session_id = uuid.uuid4()
    token = create_csrf_token(session_id, SECRET)

    assert verify_csrf_token(token, session_id, SECRET) is True
    assert verify_csrf_token(token, uuid.uuid4(), SECRET) is False
    assert verify_csrf_token(f"{token}tampered", session_id, SECRET) is False
    assert verify_csrf_token("", session_id, SECRET) is False
    assert verify_csrf_token("not.a.valid.token", session_id, SECRET) is False


def test_rate_limit_keys_are_deterministic_and_separated_by_action() -> None:
    first = rate_limit_key(SECRET, action="login_email", value="owner@example.com")
    second = rate_limit_key(SECRET, action="login_email", value="owner@example.com")
    other_action = rate_limit_key(SECRET, action="login_ip", value="owner@example.com")

    assert first == second
    assert first != other_action
    assert len(first) == 32
