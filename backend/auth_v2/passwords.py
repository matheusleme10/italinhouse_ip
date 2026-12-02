"""Hash e verificação de senha. Padrão do portal: Argon2id (argon2-cffi).

A verificação detecta o formato pelo prefixo e só aceita formatos com sal e custo adaptativo:
`$argon2…` (padrão), bcrypt (se a biblioteca existir) e pbkdf2_sha256 (Django). SHA-256 puro (sem sal) é
RECUSADO. Nenhuma senha ou hash real é registrada em logs.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PBKDF2_MIN_ITER = 600_000

_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, salt_len=16, type=Type.ID)
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1, hash_len=32, salt_len=16, type=Type.ID)


class UnsupportedHashFormat(Exception):
    pass


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    needs_rehash: bool = False


def detect_format(stored: str | None) -> str:
    if not stored or not isinstance(stored, str):
        return "empty"
    if stored.startswith("$argon2id$"):
        return "argon2id"
    if stored.startswith("$argon2"):
        return "argon2_other"
    if re.match(r"^\$2[abxy]\$\d{2}\$", stored):
        return "bcrypt"
    if stored.startswith("pbkdf2_sha256$"):
        return "django_pbkdf2_sha256"
    if re.match(r"^[0-9a-fA-F]{64}$", stored):
        return "sha256_hex_unsalted"
    return "unknown"


def hash_password(password: str, *, fast_for_tests: bool = False) -> str:
    return (_TEST_HASHER if fast_for_tests else _HASHER).hash(password)


def verify_password(password: str, stored: str | None) -> VerifyResult:
    """(ok, needs_rehash). Senha errada nunca lança; formato não verificável => UnsupportedHashFormat."""
    fmt = detect_format(stored)
    if fmt in ("empty", "unknown", "sha256_hex_unsalted"):
        raise UnsupportedHashFormat(fmt)
    assert stored is not None
    if fmt in ("argon2id", "argon2_other"):
        try:
            _HASHER.verify(stored, password)
        except VerifyMismatchError:
            return VerifyResult(False)
        except (InvalidHashError, VerificationError) as exc:
            raise UnsupportedHashFormat("argon2_invalido") from exc
        try:
            return VerifyResult(True, needs_rehash=fmt != "argon2id" or _HASHER.check_needs_rehash(stored))
        except InvalidHashError:
            return VerifyResult(True)
    pw = password.encode("utf-8")
    if fmt == "django_pbkdf2_sha256":
        try:
            _, iters, salt, b64 = stored.split("$", 3)
            dk = hashlib.pbkdf2_hmac("sha256", pw, salt.encode("utf-8"), int(iters))
        except (ValueError, TypeError) as exc:
            raise UnsupportedHashFormat("pbkdf2_invalido") from exc
        ok = hmac.compare_digest(base64.b64encode(dk).decode("ascii"), b64)
        return VerifyResult(ok, needs_rehash=ok)
    if fmt == "bcrypt":
        try:
            import bcrypt
        except ImportError as exc:
            raise UnsupportedHashFormat("bcrypt") from exc
        try:
            ok = bcrypt.checkpw(pw[:72], stored.encode("ascii"))
        except ValueError as exc:
            raise UnsupportedHashFormat("bcrypt_invalido") from exc
        return VerifyResult(ok, needs_rehash=ok)
    raise UnsupportedHashFormat(fmt)


# Hash fictício (igualar o tempo quando o usuário não existe). Mesmos parâmetros do hash real.
DUMMY_HASH = _HASHER.hash("dummy-never-matches-" + secrets.token_hex(8))

_COMMON_WEAK = {"123456789012", "password1234", "senha1234567", "italinhouse123", "qwertyuiop12", "italinhouse2026"}


def validate_new_password(password: str, *, username: str = "", email: str = "") -> list[str]:
    """Política de senha nova. Retorna lista de problemas (vazia = ok)."""
    problems: list[str] = []
    if not isinstance(password, str):
        return ["Entrada inválida."]
    if len(password) < 12:
        problems.append("A senha deve ter ao menos 12 caracteres.")
    if len(password) > 128:
        problems.append("A senha deve ter no máximo 128 caracteres.")
    low = password.lower()
    for ident in {str(username).lower(), str(email).lower().split("@")[0] if email else ""}:
        if ident and len(ident) >= 3 and ident in low:
            problems.append("A senha não pode conter o usuário ou o e-mail.")
            break
    if low in _COMMON_WEAK or len(set(password)) < 5:
        problems.append("Senha fraca demais.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"[0-9\W_]", password):
        problems.append("Use letras e ao menos um número ou símbolo.")
    return problems


def random_unusable_hash() -> str:
    """Hash de uma senha aleatória descartada: a conta nasce sem senha utilizável (o usuário define pelo link)."""
    return _HASHER.hash(secrets.token_urlsafe(48))
