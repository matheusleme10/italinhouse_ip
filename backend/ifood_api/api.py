"""Chamadas autenticadas ao iFood. `get` (leitura) e `execute` (escritas da homologação do Catalog).

Renova o token e repete UMA vez após 401. O corpo enviado nunca é registrado em log aqui (quem chama decide o que auditar).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .auth import TokenManager
from .config import UUID_RE
from .errors import IFoodError
from .events import emit
from .transport import Transport

_CODE_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,60}$")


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


def _upstream_code(payload: Any) -> str | None:
    """Código de erro do iFood (`code`, `error_code`/`errorCode`, ou `error.code`), só se tiver formato de código."""
    if not isinstance(payload, dict):
        return None
    candidates = [payload.get("code"), payload.get("error_code"), payload.get("errorCode")]
    if isinstance(payload.get("error"), dict):
        candidates.append(payload["error"].get("code"))
    for value in candidates:
        if isinstance(value, (str, int)) and _CODE_RE.match(str(value)):
            return str(value)
    return None


@dataclass(frozen=True)
class ApiResult:
    status: int
    payload: Any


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
        return (await self.execute("GET", path, label=label, params=params, allow_404=allow_404)).payload

    async def execute(self, method: str, path: str, *, label: str, params: dict[str, Any] | None = None, json_body: Any = None,
                      raw_body: bytes | None = None, allow_404: bool = False, write: bool = False) -> ApiResult:
        """Executa a chamada e devolve status + corpo. `write=True` muda só o mapeamento de erros (400/422 -> `rejected`)."""
        token = await self.tokens.get()
        response = await self._once(method, token.value, path, label, params, json_body, raw_body)
        if response.status_code == 401:
            self.tokens.invalidate(token)
            token = await self.tokens.get(force=False)
            response = await self._once(method, token.value, path, label, params, json_body, raw_body)
            if response.status_code == 401:
                raise IFoodError("auth", "O iFood recusou o token mesmo após renovar.", upstream_status=401)
        return ApiResult(response.status_code, self._parse(response, allow_404=allow_404, write=write))

    async def _once(self, method: str, token: str, path: str, label: str, params: dict[str, Any] | None,
                    json_body: Any = None, raw_body: bytes | None = None):
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        if raw_body is not None:
            headers["Content-Type"] = "application/json"
        return await self.transport.send(method, path, label=f"{method} {label}", params=params, headers=headers,
                                         json=json_body, content=raw_body)

    def _parse(self, response, *, allow_404: bool, write: bool = False) -> Any:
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
        code = _upstream_code(payload)
        if status == 204:
            return None
        if status in (401,):
            raise IFoodError("auth", text, upstream_status=status, upstream_code=code)
        if status == 403:
            raise IFoodError("forbidden", text or "O aplicativo não tem permissão para este recurso/loja.", upstream_status=status,
                             upstream_code=code)
        if status == 404:
            raise IFoodError("not_found", text, upstream_status=status, upstream_code=code)
        if status == 409:
            raise IFoodError("conflict", text, upstream_status=status, upstream_code=code)
        if 400 <= status < 500:
            raise IFoodError("rejected" if write else "bad_request", text, upstream_status=status, upstream_code=code)
        emit("ifood_unexpected_status", status=status)
        raise IFoodError("upstream", text, upstream_status=status, upstream_code=code)
