"""Chamadas autenticadas (SOMENTE GET nesta etapa). Renova o token e repete UMA vez após 401."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .auth import TokenManager
from .config import UUID_RE
from .errors import IFoodError
from .events import emit
from .transport import Transport


def _message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        value = payload.get("message") or payload.get("error_description") or payload.get("error")
        if isinstance(value, dict):
            value = value.get("message") or value.get("description")
        if value:
            return str(value)
    if isinstance(payload, str) and payload.strip():
        return payload
    return fallback


class IFoodApi:
    def __init__(self, transport: Transport, tokens: TokenManager):
        self.transport = transport
        self.tokens = tokens

    @staticmethod
    def seg(value: str) -> str:
        """Segmento de caminho seguro (IDs de loja/catálogo/categoria): sem barras, pontos ou espaços."""
        text = str(value or "").strip()
        if not text or len(text) > 80 or not all(c.isalnum() or c in "-_" for c in text):
            raise IFoodError("bad_request", "Identificador inválido.")
        return quote(text, safe="")

    @staticmethod
    def merchant_id(value: str) -> str:
        text = str(value or "").strip().lower()
        if not UUID_RE.fullmatch(text):
            raise IFoodError("bad_request", "ID de loja inválido.")
        return text

    async def get(self, path: str, *, label: str, params: dict[str, Any] | None = None, allow_404: bool = False) -> Any:
        """`label` é o caminho com placeholders (ex.: /catalog/v2.0/merchants/{merchantId}/catalogs): vai para os logs."""
        token = await self.tokens.get()
        response = await self._once(token.value, path, label, params)
        if response.status_code == 401:
            self.tokens.invalidate(token)
            token = await self.tokens.get(force=False)
            response = await self._once(token.value, path, label, params)
            if response.status_code == 401:
                raise IFoodError("auth", "O iFood recusou o token mesmo após renovar.", upstream_status=401)
        return self._parse(response, allow_404=allow_404)

    async def _once(self, token: str, path: str, label: str, params: dict[str, Any] | None):
        return await self.transport.send("GET", path, label=f"GET {label}", params=params,
                                         headers={"Accept": "application/json", "Authorization": f"Bearer {token}"})

    def _parse(self, response, *, allow_404: bool) -> Any:
        status = response.status_code
        try:
            payload = response.json() if response.content else None
        except ValueError:
            payload = response.text if response.content else None
        if 200 <= status < 300:
            return payload
        if status == 404 and allow_404:
            return None
        text = self.tokens.sanitize(_message(payload, f"O iFood respondeu {status}."))
        if status == 204:
            return None
        if status in (401,):
            raise IFoodError("auth", text, upstream_status=status)
        if status == 403:
            raise IFoodError("forbidden", text or "O aplicativo não tem permissão para este recurso/loja.", upstream_status=status)
        if status == 404:
            raise IFoodError("not_found", text, upstream_status=status)
        if 400 <= status < 500:
            raise IFoodError("bad_request", text, upstream_status=status)
        emit("ifood_unexpected_status", status=status)
        raise IFoodError("upstream", text, upstream_status=status)
