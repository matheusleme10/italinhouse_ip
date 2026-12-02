"""Tokens assinados com separação de domínio, sessão sem tabela e CSRF.

Ideia central (compatível com as duas tabelas): a sessão é um token assinado
sem estado no servidor; o servidor revalida o usuário em `usuarios_portal` a
cada requisição (is_active, role, id_unidades) e confere a "impressão" do hash
da senha (pwf). Trocar/redefinir a senha invalida TODAS as sessões e convites/
reset pendentes sem nenhuma coluna nova. Revogação individual / "sair de todos
os dispositivos" sem trocar senha exige armazenamento extra (ver doc 04).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass


class TokenError(Exception):
    pass


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class TokenSigner:
    """Chave-mestra única → subchaves por propósito (HMAC). Um token de 'reset'
    nunca é aceito como 'session'. A chave-mestra deve ser DIFERENTE do
    SESSION_SECRET do login legado."""

    def __init__(self, master_key: bytes):
        if len(master_key) < 32:
            raise ValueError("chave-mestra precisa de >= 32 bytes")
        self._master = master_key

    def _subkey(self, purpose: str) -> bytes:
        return hmac.new(self._master, f"portal-auth-v2:{purpose}".encode(), hashlib.sha256).digest()

    def sign(self, purpose: str, payload: dict) -> str:
        body = _b64u(json.dumps({**payload, "p": purpose}, separators=(",", ":"), sort_keys=True).encode())
        sig = _b64u(hmac.new(self._subkey(purpose), body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify(self, purpose: str, token: str, *, now: float) -> dict:
        try:
            body, sig = token.split(".", 1)
            expected = _b64u(hmac.new(self._subkey(purpose), body.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(sig, expected):
                raise TokenError("assinatura")
            data = json.loads(_b64u_dec(body))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise TokenError("malformado") from exc
        if data.get("p") != purpose:
            raise TokenError("propósito")
        if not isinstance(data.get("exp"), (int, float)) or data["exp"] <= now:
            raise TokenError("expirado")
        return data

    # ---- impressão do hash da senha (não permite recuperar o hash) ----
    def password_fingerprint(self, password_hash: str) -> str:
        return _b64u(hmac.new(self._subkey("pwf"), password_hash.encode(), hashlib.sha256).digest())[:22]

    # ---- CSRF: token derivado do id da sessão ----
    def csrf_token(self, sid: str) -> str:
        return _b64u(hmac.new(self._subkey("csrf"), sid.encode(), hashlib.sha256).digest())


@dataclass(frozen=True)
class SessionPolicy:
    absolute_seconds: int = 8 * 3600     # teto absoluto (igual ao legado)
    idle_seconds: int = 30 * 60          # inatividade
    refresh_after_seconds: int = 5 * 60  # reemite o cookie (deslizante) após este tempo
    admin_idle_seconds: int = 15 * 60    # perfis administrativos: janela menor


def new_session_claims(uid: int, pwf: str, policy: SessionPolicy, now: float) -> dict:
    return {
        "uid": uid,
        "sid": secrets.token_urlsafe(16),
        "iat": int(now),
        "seen": int(now),
        "exp": int(now) + policy.absolute_seconds,
        "pwf": pwf,
    }


def idle_expired(claims: dict, policy: SessionPolicy, now: float, *, admin: bool) -> bool:
    limit = policy.admin_idle_seconds if admin else policy.idle_seconds
    return now - claims["seen"] > limit
