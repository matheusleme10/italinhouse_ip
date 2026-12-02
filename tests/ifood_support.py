"""Apoio para os testes da integração oficial do iFood (Catalog/Merchant): tudo offline, dados fictícios.

`FakeIFood` imita o suficiente do iFood para os cenários de homologação: guarda as chamadas recebidas (método, caminho,
query, corpo) e responde conforme regras registradas. Nenhum teste toca a rede real (ver `offline` nos arquivos de teste).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

import httpx

from backend.ifood_api.config import IFoodSettings
from backend.ifood_api.runtime import IFoodRuntime
from backend.ifood_api.transport import Transport

CID, SECRET = "client-id-ficticio", "client-secret-ficticio-NAO-VAZAR"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.token-ficticio-NAO-VAZAR.assinatura-ficticia"
TEST_MERCHANT = "6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b"
OTHER_MERCHANT = "11111111-2222-4333-8444-555555555555"
CATALOG = "11111111-aaaa-4bbb-8ccc-222222222222"
CATEGORY = "99999999-aaaa-4bbb-8ccc-000000000001"
BASE_CAT = f"/catalog/v2.0/merchants/{TEST_MERCHANT}"


def token_ok(expires: int = 3600) -> httpx.Response:
    return httpx.Response(200, json={"accessToken": TOKEN, "type": "bearer", "expiresIn": expires})


@dataclass
class Call:
    method: str
    path: str
    query: dict
    body: object
    raw: bytes

    @property
    def is_write(self) -> bool:
        return self.method in ("POST", "PUT", "PATCH", "DELETE") and "oauth/token" not in self.path


@dataclass
class FakeIFood:
    """Registra as chamadas e responde por regras `(método, sufixo do caminho) -> resposta ou função`."""
    rules: dict = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)

    def on(self, method: str, path: str, response) -> "FakeIFood":
        self.rules[(method.upper(), path)] = response
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/oauth/token"):
            return token_ok()
        raw = request.content or b""
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = "<json inválido>"
        call = Call(request.method, path, dict(request.url.params), body, raw)
        self.calls.append(call)
        rule = self.rules.get((request.method, path))
        if rule is None:
            return httpx.Response(404, json={"code": "NotFound", "message": f"sem regra para {request.method} {path}"})
        return rule(call) if callable(rule) else rule

    def writes(self) -> list[Call]:
        return [c for c in self.calls if c.is_write]


def make_runtime(handler: Callable, **overrides):
    """Runtime com transporte falso. `sleeps` registra as esperas do backoff (sem dormir de verdade)."""
    settings = IFoodSettings(client_id=CID, client_secret=SECRET, backoff_base=0.5, backoff_max=8.0, snapshot_ttl=0.0, **overrides)
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)

    client = httpx.AsyncClient(base_url=settings.base_url, transport=httpx.MockTransport(handler))
    transport = Transport(settings, client=client, sleep=sleep, jitter=lambda: 1.0)
    return IFoodRuntime(settings, transport=transport), sleeps
