"""Apoio para os testes da integração oficial do iFood (Catalog/Merchant): tudo offline, dados fictícios.

`FakeIFood` imita o suficiente do iFood para os cenários de homologação: guarda as chamadas recebidas (método, caminho,
query, corpo) e responde conforme regras registradas. Nenhum teste toca a rede real (ver `offline` nos arquivos de teste).
"""
from __future__ import annotations

import copy
import json
import re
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
    patterns: list = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)

    def on(self, method: str, path: str, response) -> "FakeIFood":
        self.rules[(method.upper(), path)] = response
        return self

    def on_re(self, method: str, pattern: str, handler) -> "FakeIFood":
        """Rota dinâmica: `handler(call, match)` (ids gerados pelo portal não são conhecidos de antemão)."""
        self.patterns.append((method.upper(), re.compile(pattern), handler))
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
            for method, regex, handler in self.patterns:
                match = regex.fullmatch(path)
                if method == request.method and match:
                    return handler(call, match)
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


class FakeClock:
    """Relógio determinístico: `sleep` avança o tempo (o teste não dorme de verdade)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class MemoryStore:
    """ObjectStorage em memória (contrato de backend/storage.py) para testar a auditoria sem Blob."""

    def __init__(self, fail: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail = fail

    async def put(self, path, data, *, content_type, cache_max_age=0):
        if self.fail:
            raise RuntimeError("armazenamento indisponível")
        self.objects[path] = data

    async def get(self, path):
        return self.objects.get(path)

    async def get_many(self, paths, *, concurrency=12):
        return [self.objects.get(p) for p in paths]

    async def list_paths(self, prefix, *, limit):
        return sorted(p for p in self.objects if p.startswith(prefix))[:limit]


class CatalogStore:
    """Mini-iFood com estado para o Catalog: PUT/GET flat/PATCH preço-status/categorias. `lag` = nº de leituras que ainda
    devolvem o valor ANTIGO depois de um PATCH (simula a propagação).

    `catalog_contexts=None` (padrão, legado): aceita e guarda modificador para QUALQUER contexto.
    `catalog_contexts=("DEFAULT",)`: comportamento REAL observado na homologação — `GET catalogs` devolve só esses contextos e a
    API NÃO guarda `contextModifier` de contexto que o catálogo não tem (ele herda a raiz); o modificador criado por um PATCH de
    status traz só `catalogContext`, `status` e `itemContextId` (sem `price`)."""

    def __init__(self, fake: "FakeIFood", merchant: str = TEST_MERCHANT, lag: int = 0, catalog_contexts: tuple | None = None) -> None:
        self.items: dict[str, dict] = {}
        self.categories: dict[str, dict] = {}
        self.pending: dict[str, list] = {}
        self.lag = lag
        self.catalog_contexts = tuple(catalog_contexts) if catalog_contexts is not None else None
        self.reads = 0
        self.merge_hook: Callable | None = None                     # testes: efeito colateral do merge patch (simula iFood que mexe em outro campo)
        base = f"/catalog/v2.0/merchants/{merchant}"
        uuid = r"[0-9a-f\-]{36}"
        fake.on_re("POST", rf"{base}/catalogs/[^/]+/categories", self._create_category)
        fake.on_re("PATCH", rf"{base}/catalogs/[^/]+/categories/({uuid})", self._patch_category)
        fake.on_re("PUT", rf"{base}/items", self._put_item)
        fake.on_re("GET", rf"{base}/items/({uuid})/flat", self._flat)
        fake.on_re("PATCH", rf"{base}/items/({uuid})", self._merge_patch)
        fake.on_re("PATCH", rf"{base}/items/price", self._price)
        fake.on_re("PATCH", rf"{base}/items/status", self._status)
        fake.on_re("PATCH", rf"{base}/options/price", self._option_price)
        fake.on_re("PATCH", rf"{base}/options/status", self._option_status)
        if self.catalog_contexts is not None:
            fake.on("GET", f"{base}/catalogs", lambda _call: httpx.Response(200, json=[{
                "catalogId": CATALOG, "status": "AVAILABLE", "context": list(self.catalog_contexts), "modifiedAt": "2026-12-02T12:00:00Z",
                "groupId": "g-1"}]))

    # -- contexto: o legado cria modificador para qualquer contexto; o "real" só para os do catálogo
    def _set_context(self, entity: dict, context: str, *, status=None, price=None) -> None:
        if self.catalog_contexts is not None and context not in self.catalog_contexts:
            return                                                # a API real ignora: o contexto herda a raiz
        modifiers = entity.setdefault("contextModifiers", [])
        for modifier in modifiers:
            if modifier["catalogContext"] == context:
                if status is not None:
                    modifier["status"] = status
                if price is not None:
                    modifier["price"] = {"value": price}
                return
        fresh: dict = {"catalogContext": context}
        if self.catalog_contexts is not None:
            fresh["itemContextId"] = f"ctx-{context.lower()}-0001"
            if status is not None:
                fresh["status"] = status
            if price is not None:
                fresh["price"] = {"value": price}
        else:                                                     # legado
            fresh["status"] = status if status is not None else entity.get("status")
            if price is not None:
                fresh["price"] = {"value": price}
        modifiers.append(fresh)

    def _create_category(self, call, _m):
        self.categories[call.body["id"]] = dict(call.body)
        return httpx.Response(201, json=call.body)

    def _patch_category(self, call, m):
        if m.group(1) not in self.categories:
            return httpx.Response(404, json={"code": "NotFound", "message": "Categoria não encontrada"})
        self.categories[m.group(1)].update(call.body)
        return httpx.Response(200, json=self.categories[m.group(1)])

    def _put_item(self, call, _m):
        body = call.body
        if not isinstance(body, dict) or not body.get("item", {}).get("name", body.get("products", [{}])[0].get("name") if body.get("products") else None):
            return httpx.Response(400, json={"code": "BadRequest", "message": "Campos obrigatórios ausentes"})
        stored = copy.deepcopy(body)
        if self.catalog_contexts is not None:                      # a API real não guarda modificador de contexto fora do catálogo
            item = stored.get("item", {})
            if item.get("contextModifiers"):
                item["contextModifiers"] = [m for m in item["contextModifiers"] if m.get("catalogContext") in self.catalog_contexts]
        self.items[body["item"]["id"]] = stored
        return httpx.Response(200, json={})

    def _flat(self, call, m):
        item_id = m.group(1)
        self.reads += 1
        if item_id not in self.items:
            return httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"})
        queue = self.pending.get(item_id)
        if queue and queue[0] > 0:
            queue[0] -= 1                                         # ainda propagando: devolve o estado antigo
            return httpx.Response(200, json=queue[1])
        return httpx.Response(200, json=copy.deepcopy(self.items[item_id]))

    MERGE_FIELDS = ("status", "price", "externalCode", "index", "shifts")      # corpo do PATCH /items/{itemId} (OpenAPI Catalog v2)
    SHIFT_KEYS = {"startTime", "endTime", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}

    def _merge_patch(self, call, m):
        """`PATCH /items/{itemId}` = JSON Merge Patch (RFC 7386): só os campos enviados mudam (lista é SUBSTITUÍDA); resposta 200 sem corpo."""
        item_id = m.group(1)
        body = call.body
        if item_id not in self.items:
            return httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"})
        if not isinstance(body, dict) or not body or set(body) - set(self.MERGE_FIELDS):
            return httpx.Response(400, json={"code": "BadRequest", "message": "Corpo inválido para o merge patch do item"})
        for shift in body.get("shifts") or []:
            required_ok = isinstance(shift, dict) and set(shift) == self.SHIFT_KEYS
            if not required_ok or any(not isinstance(shift[d], bool) for d in self.SHIFT_KEYS - {"startTime", "endTime"}):
                return httpx.Response(400, json={"code": "BadRequest", "message": "Shift inválido (todos os campos são obrigatórios)"})
        self._hold_old(item_id)
        item = self.items[item_id]["item"]
        for key, value in body.items():
            item[key] = copy.deepcopy(value)
        if self.merge_hook:
            self.merge_hook(item)
        return httpx.Response(200)

    def _hold_old(self, item_id):
        if self.lag:
            self.pending[item_id] = [self.lag, copy.deepcopy(self.items[item_id])]

    def _price(self, call, _m):
        body = call.body
        if body["itemId"] not in self.items:
            return httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"})
        self._hold_old(body["itemId"])
        item = self.items[body["itemId"]]["item"]
        if body.get("price"):
            item["price"] = body["price"]
        for entry in body.get("priceByCatalog", []):
            self._set_context(item, entry["catalogContext"], price=entry["value"])
        return httpx.Response(200, json=body)

    def _status(self, call, _m):
        body = call.body
        if body["itemId"] not in self.items:
            return httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"})
        self._hold_old(body["itemId"])
        item = self.items[body["itemId"]]["item"]
        if body.get("status"):
            item["status"] = body["status"]
        for entry in body.get("statusByCatalog", []):
            self._set_context(item, entry["catalogContext"], status=entry["status"])
        return httpx.Response(200, json=body)

    def _find_option(self, option_id):
        for stored in self.items.values():
            for option in stored.get("options") or []:
                if option.get("id") == option_id:
                    return stored, option
        return None, None

    def _option_price(self, call, _m):
        body = call.body
        stored, option = self._find_option(body["optionId"])
        if option is None:
            return httpx.Response(404, json={"code": "NotFound", "message": "Opção não encontrada"})
        self._hold_old(next(k for k, v in self.items.items() if v is stored))
        if body.get("price"):
            option["price"] = body["price"]
        for entry in body.get("priceByCatalog", []):
            self._set_context(option, entry["catalogContext"], price=entry["value"])
        return httpx.Response(200, json=body)

    def _option_status(self, call, _m):
        body = call.body
        stored, option = self._find_option(body["optionId"])
        if option is None:
            return httpx.Response(404, json={"code": "NotFound", "message": "Opção não encontrada"})
        self._hold_old(next(k for k, v in self.items.items() if v is stored))
        if body.get("status"):
            option["status"] = body["status"]
        for entry in body.get("statusByCatalog", []):
            self._set_context(option, entry["catalogContext"], status=entry["status"])
        return httpx.Response(200, json=body)
