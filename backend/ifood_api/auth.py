"""OAuth2 `client_credentials` (aplicativo centralizado) com reaproveitamento do token até expirar.

Documentação: POST /authentication/v1.0/oauth/token, form: grantType, clientId, clientSecret; resposta com
accessToken, type, expiresIn (segundos — a documentação cita 3 h e 6 h em páginas diferentes, então o valor
retornado é a fonte da verdade). Aplicativos centralizados NÃO recebem refresh token: renova-se pedindo outro token.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Callable

from .config import IFoodSettings
from .errors import IFoodError
from .events import emit
from .transport import Transport

TOKEN_PATH = "/authentication/v1.0/oauth/token"
TOKEN_LABEL = "POST /authentication/v1.0/oauth/token"
DEFAULT_TTL = 3 * 3600          # conservador se o iFood não informar expiresIn
MAX_TOKEN_CHARS = 8000          # limite documentado para o tamanho do token


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    expires_at: float
    expires_in: int

    def __repr__(self) -> str:      # nunca expõe o valor
        return f"AccessToken(expires_in={self.expires_in}, value=[protegido])"


def _message(payload: object, fallback: str) -> str:
    if isinstance(payload, dict):
        for key in ("error_description", "errorDescription", "message", "error"):
            value = payload.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("description")
            if value:
                return str(value)
    return fallback


class TokenManager:
    def __init__(self, settings: IFoodSettings, transport: Transport, clock: Callable[[], float] = time.time):
        self._s = settings
        self._transport = transport
        self._clock = clock
        self._token: AccessToken | None = None
        self._lock = asyncio.Lock()
        self.requests_made = 0                      # diagnóstico/testes: quantas vezes o iFood foi chamado

    def _fresh(self, now: float) -> bool:
        if not self._token:
            return False
        margin = min(self._s.token_margin, self._token.expires_in / 4)     # token curto não pode nascer "vencido"
        return self._token.expires_at - margin > now

    def sanitize(self, text: str) -> str:
        for secret in (self._s.client_id, self._s.client_secret, self._token.value if self._token else ""):
            if secret:
                text = text.replace(secret, "[protegido]")
        return text[:500]

    def status(self) -> dict:
        now = self._clock()
        return {"hasToken": self._fresh(now), "expiresIn": int(self._token.expires_at - now) if self._fresh(now) else None}

    def invalidate(self, token: AccessToken | None = None) -> None:
        """Descarta o token (ex.: 401). Se `token` for informado, só descarta se ainda for o atual — evita que
        várias requisições concorrentes derrubem um token recém-renovado."""
        if token is None or (self._token is not None and self._token.value == token.value):
            self._token = None

    async def get(self, *, force: bool = False) -> AccessToken:
        s = self._s
        if not s.configured:
            raise IFoodError("config", "Credenciais do iFood não configuradas no servidor (IFOOD_CLIENT_ID / IFOOD_CLIENT_SECRET).")
        if not force and self._fresh(self._clock()):
            return self._token                      # type: ignore[return-value]
        async with self._lock:                      # uma única renovação por vez (single-flight)
            if not force and self._fresh(self._clock()):
                return self._token                  # type: ignore[return-value]
            self.requests_made += 1
            try:
                response = await self._transport.send(
                    "POST", TOKEN_PATH, label=TOKEN_LABEL,
                    headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
                    data={"grantType": "client_credentials", "clientId": s.client_id, "clientSecret": s.client_secret},
                )
            except IFoodError as error:
                emit("ifood_auth", outcome="transport_error", kind=error.kind)
                raise
            try:
                payload = response.json() if response.content else {}
            except ValueError:
                payload = {}
            if not response.is_success:
                self._token = None
                text = self.sanitize(_message(payload, "O iFood recusou as credenciais."))
                if "no permissions granted to client" in text.lower():
                    text = ("O aplicativo não tem permissões liberadas. Verifique os módulos habilitados e se há "
                            "ao menos uma loja autorizada no Portal do Desenvolvedor.")
                emit("ifood_auth", outcome="rejected", status=response.status_code)
                kind = "auth" if response.status_code in (400, 401, 403) else "upstream"
                raise IFoodError(kind, text, upstream_status=response.status_code)
            value = payload.get("accessToken") if isinstance(payload, dict) else None
            if not isinstance(value, str) or not value or len(value) > MAX_TOKEN_CHARS:
                emit("ifood_auth", outcome="invalid_response")
                raise IFoodError("invalid_response", "O iFood não retornou um accessToken válido.")
            try:
                expires_in = int(payload.get("expiresIn") or DEFAULT_TTL)
            except (TypeError, ValueError):
                expires_in = DEFAULT_TTL
            expires_in = max(60, expires_in)
            now = self._clock()
            self._token = AccessToken(value=value, expires_at=now + expires_in, expires_in=expires_in)
            emit("ifood_auth", outcome="token_issued", expiresIn=expires_in)
            return self._token
