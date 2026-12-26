import base64
import hashlib
import hmac
import secrets
import uuid
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type
from pydantic import SecretStr

_PASSWORD_HASHER: Final = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# A valid Argon2id hash of a random value that is never accepted as a password.
# Unknown-email logins verify against this so the failure path costs the same as a
# known-email login instead of leaking account existence through timing.
_DUMMY_PASSWORD_HASH: Final = (
    "$argon2id$v=19$m=65536,t=3,p=4$ZX1Fre+9APnE9v6Ix49yLA"  # noqa: S105
    "$eCXZ5Mr2dDz9O06JFAw953M6RjNhJ/RRu1DBmJUJ7Wo"
)

_CSRF_VERSION: Final = "v1"
_CSRF_MAX_LENGTH: Final = 256


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except InvalidHashError, VerificationError:
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _PASSWORD_HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def verify_dummy_password(password: str) -> None:
    """Consume the same verification work as a real account lookup."""

    verify_password(_DUMMY_PASSWORD_HASH, password)


def generate_session_token() -> str:
    """Return a 256-bit opaque session token for the HttpOnly cookie."""

    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def generate_heartbeat_token() -> str:
    """Return a 256-bit bearer secret for a monitor heartbeat URL."""

    return f"cp_hb_{secrets.token_urlsafe(32)}"


def hash_heartbeat_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def generate_password_reset_token() -> str:
    """Return a 256-bit single-use password reset token for an email link."""

    return f"cp_pw_{secrets.token_urlsafe(32)}"


def hash_password_reset_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _base64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _csrf_signature(payload: str, secret: SecretStr) -> str:
    key = secret.get_secret_value().encode("utf-8")
    message = f"cronpulse-csrf:{payload}".encode()
    return _base64url_encode(hmac.new(key, message, hashlib.sha256).digest())


def create_csrf_token(session_id: uuid.UUID, secret: SecretStr) -> str:
    """Create a signed CSRF token bound to one server-side session."""

    nonce = secrets.token_urlsafe(18)
    payload = f"{_CSRF_VERSION}.{session_id}.{nonce}"
    return f"{payload}.{_csrf_signature(payload, secret)}"


def verify_csrf_token(token: str, session_id: uuid.UUID, secret: SecretStr) -> bool:
    if not token or len(token) > _CSRF_MAX_LENGTH:
        return False

    parts = token.split(".")
    if len(parts) != 4:
        return False

    version, token_session_id, nonce, signature = parts
    if version != _CSRF_VERSION or not nonce:
        return False

    try:
        parsed_session_id = uuid.UUID(token_session_id)
    except ValueError:
        return False
    if parsed_session_id != session_id:
        return False

    payload = f"{version}.{token_session_id}.{nonce}"
    expected = _csrf_signature(payload, secret)
    return hmac.compare_digest(signature, expected)


def rate_limit_key(secret: SecretStr, *, action: str, value: str) -> bytes:
    """Hash a throttling dimension so raw IPs and emails are not stored."""

    key = secret.get_secret_value().encode("utf-8")
    message = f"cronpulse-rate-limit:{action}:{value}".encode()
    return hmac.new(key, message, hashlib.sha256).digest()
