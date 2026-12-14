"""Password hashing, also used by the installer before the API container exists."""

import hashlib
import re
import secrets
import sys

_PREFIX = "scrypt:32768:8:3"
_FORMAT = re.compile(r"scrypt:32768:8:3:([0-9a-f]{32}):([0-9a-f]{64})")


def _digest(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=32768, r=8, p=3, dklen=32, maxmem=64 << 20
    ).hex()


def make_hash(password: str) -> str:
    if not 16 <= len(password) <= 256 or not password.strip():
        raise ValueError("Используйте пароль от 16 до 256 символов.")
    salt = secrets.token_bytes(16)
    return f"{_PREFIX}:{salt.hex()}:{_digest(password, salt)}"


def valid_hash(value: str) -> bool:
    return _FORMAT.fullmatch(value) is not None


def verify(password: str, encoded: str | None) -> bool:
    # The same bounded work for a missing or disabled account.
    match = _FORMAT.fullmatch(encoded or "")
    salt = bytes.fromhex(match[1]) if match else bytes(16)
    expected = match[2] if match else "0" * 64
    return secrets.compare_digest(_digest(password, salt), expected) and bool(match)


if __name__ == "__main__":
    if sys.stdout.isatty():
        raise SystemExit("Направьте результат в защищённый файл.")
    try:
        print(make_hash(sys.stdin.readline().rstrip("\r\n")))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
