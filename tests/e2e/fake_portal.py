"""Servidor dos testes de NAVEGADOR (e2e) do portal — nunca fala com o iFood real.

O que é real: os roteadores `/api/ifood/official/*` (leitura) e `/api/ifood/official/homologation/*` (escritas), o serviço de
homologação, a classificação de disponibilidade, as travas de segurança (estágio, flag, loja de teste, cabeçalho de confirmação), a
conferência por leitura posterior de 2 s e a auditoria. O que é simulado: o iFood (mini-iFood com estado, em memória), a sessão
(sempre administrador), o armazenamento da auditoria (memória) e o frontend (o `dist/` do `vite build`).
NÃO é o `backend.main`: não há banco, Blob, login nem as rotas de monitoramento. Rotas `/__e2e/*` só existem aqui (controle do teste).

Uso: `python -m uvicorn fake_portal:app --app-dir tests/e2e --port 8788` (o runner `run.mjs` faz isso e define E2E_DIST).
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import os
import re
import sys
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from ifood_support import CATALOG, OTHER_MERCHANT, TEST_MERCHANT, CatalogStore, FakeIFood, MemoryStore  # noqa: E402

from backend.ifood_api import routes as official_routes  # noqa: E402
from backend.ifood_api import routes_write as write_routes  # noqa: E402
from backend.ifood_api import runtime as rt_mod  # noqa: E402
from backend.ifood_api.audit import AuditTrail  # noqa: E402
from backend.ifood_api.config import IFoodSettings  # noqa: E402
from backend.ifood_api.runtime import IFoodRuntime  # noqa: E402
from backend.ifood_api.transport import Transport  # noqa: E402

AVAILABLE, UNAVAILABLE = "AVAILABLE", "UNAVAILABLE"
M1, M2 = TEST_MERCHANT, OTHER_MERCHANT
NAMES = {M1: "Ital in House - Loja Teste", M2: "Ital in House - Loja Secundária"}


def _guard_network() -> None:
    """Falha ruidosamente se algo tentar sair para a rede real (o iFood simulado usa MockTransport)."""
    def blocked(*_a, **_k):
        raise AssertionError("e2e: tentativa de usar a rede real")
    httpx.AsyncHTTPTransport.handle_async_request = blocked   # type: ignore[method-assign]
    httpx.HTTPTransport.handle_request = blocked              # type: ignore[method-assign]


_guard_network()


def _uid(n: int, block: str = "aaaaaaaa") -> str:
    return f"{block}-0000-4000-8000-{n:012d}"


CAT = {"pratos": _uid(1, "99999999"), "lanches": _uid(2, "99999999"), "sobremesas": _uid(3, "99999999"), "bebidas": _uid(4, "99999999")}
ITEMS = {"parmegiana": _uid(1), "espaguete": _uid(2), "file": _uid(3), "hamburguer": _uid(4), "sanduiche": _uid(5), "batata": _uid(6), "pudim": _uid(7),
         "feijoada": _uid(11), "pastel": _uid(12)}
OPTIONS = {"bacon": _uid(1, "cccccccc"), "queijo": _uid(2, "cccccccc"), "barbecue": _uid(3, "cccccccc")}
GROUPS = {"adicionais": _uid(1, "dddddddd"), "molhos": _uid(2, "dddddddd")}


def _mod(context: str, status: str) -> dict:
    return {"catalogContext": context, "status": status, "itemContextId": f"ctx-{context.lower()}-0001"}


def _item(item_id: str, name: str, category: str, root: str, default: str | None = None, price: float = 29.9, groups=None, options=None) -> dict:
    return {"item": {"id": item_id, "productId": f"p-{item_id[:8]}-{item_id[-4:]}", "status": root, "price": {"value": price}, "externalCode": name[:4].upper(),
                     "categoryId": category, "contextModifiers": [_mod("DEFAULT", default)] if default else []},
            "products": [{"id": f"p-{item_id[:8]}-{item_id[-4:]}", "name": name}], "optionGroups": groups or [], "options": options or []}


class World:
    """Estado do mini-iFood + o que o teste pode ajustar (`/__e2e/mode`)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        # lag: leituras do /flat que ainda devolvem o valor antigo · delayMs: atraso da listagem por loja · stuck: itens cuja restrição o iFood
        # mantém após reativar · failListing: lojas cuja listagem falha · failPatch: nº de PATCHs de status que falham (500) ·
        # slowPatchMs: atraso do PATCH · ignoreWrites: o iFood responde 200 ao PATCH (status ou agenda) mas NÃO grava (nunca propaga) ·
        # mergeSideEffect: o merge patch da agenda mexe também no preço (simula edição simultânea/efeito colateral, para a conferência de integridade)
        self.mode = {"lag": 0, "delayMs": {}, "stuck": [], "failListing": [], "failPatch": 0, "slowPatchMs": 0, "ignoreWrites": False, "mergeSideEffect": False}
        self.fake = FakeIFood()
        self.stores: dict[str, CatalogStore] = {}
        self.categories: dict[str, list[dict]] = {}
        self.restrictions: dict[str, dict[str, str]] = {M1: {}, M2: {}}
        self.listings = {M1: 0, M2: 0}
        self._seed_m1()
        self._seed_m2()
        self._wire_common()
        settings = IFoodSettings(client_id="e2e-client", client_secret="e2e-secret-ficticio", backoff_base=0.0, backoff_max=0.1, snapshot_ttl=30.0,
                                 writes_enabled=True, test_merchant_id=M1, allowed_merchants=frozenset({M1, M2}))
        client = httpx.AsyncClient(base_url=settings.base_url, transport=httpx.MockTransport(self.handler))
        runtime = IFoodRuntime(settings, transport=Transport(settings, client=client))
        rt_mod.set_runtime(runtime)
        self.audit_media = MemoryStore()

    # ------------------------------------------------------------------ dados
    def _store(self, merchant: str) -> CatalogStore:
        store = CatalogStore(self.fake, merchant=merchant, lag=0, catalog_contexts=("DEFAULT",))
        self.stores[merchant] = store
        return store

    def _seed_m1(self) -> None:
        store = self._store(M1)
        self.categories[M1] = [
            {"id": CAT["pratos"], "name": "Pratos Executivos", "status": AVAILABLE, "index": 0},
            {"id": CAT["lanches"], "name": "Lanches", "status": AVAILABLE, "index": 1},
            {"id": CAT["sobremesas"], "name": "Sobremesas", "status": UNAVAILABLE, "index": 2},
            {"id": CAT["bebidas"], "name": "Bebidas", "status": AVAILABLE, "index": 3},
        ]
        groups = [{"id": GROUPS["adicionais"], "name": "Adicionais", "status": AVAILABLE, "min": 0, "max": 2,
                   "options": [{"id": OPTIONS["bacon"]}, {"id": OPTIONS["queijo"]}]},
                  {"id": GROUPS["molhos"], "name": "Molhos", "status": AVAILABLE, "min": 0, "max": 1, "options": [{"id": OPTIONS["barbecue"]}]}]
        options = [{"id": OPTIONS["bacon"], "productId": "p-bacon", "name": "Bacon extra", "status": UNAVAILABLE, "price": {"value": 4.5}, "contextModifiers": []},
                   {"id": OPTIONS["queijo"], "productId": "p-queijo", "name": "Queijo extra", "status": AVAILABLE, "price": {"value": 3.0}, "contextModifiers": []},
                   {"id": OPTIONS["barbecue"], "productId": "p-barbecue", "name": "Molho barbecue", "status": AVAILABLE, "price": {"value": 2.0}, "contextModifiers": []}]
        for entry in (
            _item(ITEMS["parmegiana"], "Parmegiana de Frango", CAT["pratos"], UNAVAILABLE, UNAVAILABLE, 39.9),
            _item(ITEMS["espaguete"], "Espaguete à Bolonhesa", CAT["pratos"], AVAILABLE, UNAVAILABLE, 34.9),
            _item(ITEMS["file"], "Filé com Fritas", CAT["pratos"], AVAILABLE, None, 49.9, groups, options),
            _item(ITEMS["hamburguer"], "Hambúrguer Clássico", CAT["lanches"], UNAVAILABLE, UNAVAILABLE, 27.5),
            _item(ITEMS["sanduiche"], "Sanduíche Natural", CAT["lanches"], AVAILABLE, None, 18.0),         # com agenda (Seg–Sex, 11:00–15:00)
            _item(ITEMS["batata"], "Batata Frita", CAT["lanches"], AVAILABLE, None, 16.0),
            _item(ITEMS["pudim"], "Pudim de Leite", CAT["sobremesas"], AVAILABLE, None, 12.0),
        ):
            store.items[entry["item"]["id"]] = copy.deepcopy(entry)
        store.items[ITEMS["sanduiche"]]["item"]["shifts"] = [{"startTime": "11:00", "endTime": "15:00", "monday": True, "tuesday": True, "wednesday": True,
                                                              "thursday": True, "friday": True, "saturday": False, "sunday": False}]
        self.restrictions[M1] = {ITEMS["hamburguer"]: "ITEM_PAUSED", ITEMS["batata"]: "ITEM_OUT_OF_STOCK"}

    def _seed_m2(self) -> None:
        store = self._store(M2)
        self.categories[M2] = [{"id": CAT["pratos"], "name": "Pratos", "status": AVAILABLE, "index": 0}]
        for entry in (_item(ITEMS["feijoada"], "Feijoada Completa", CAT["pratos"], AVAILABLE, None, 45.0),
                      _item(ITEMS["pastel"], "Pastel de Carne", CAT["pratos"], UNAVAILABLE, UNAVAILABLE, 9.0)):
            store.items[entry["item"]["id"]] = copy.deepcopy(entry)

    # ------------------------------------------------------------------ rotas do iFood simulado
    def _wire_common(self) -> None:
        fake = self.fake
        fake.on("GET", "/merchant/v1.0/merchants", lambda _c: httpx.Response(200, json=[{"id": m, "name": NAMES[m], "corporateName": "Fictícia Ltda"} for m in (M1, M2)]))
        for merchant in (M1, M2):
            base = f"/catalog/v2.0/merchants/{merchant}"
            fake.on("GET", f"/merchant/v1.0/merchants/{merchant}", lambda _c, m=merchant: httpx.Response(200, json={"id": m, "name": NAMES[m]}))
            fake.on("GET", f"/merchant/v1.0/merchants/{merchant}/status", lambda _c: httpx.Response(200, json=[{"operation": "DELIVERY", "state": "OK"}]))
            fake.on("GET", f"/merchant/v1.0/merchants/{merchant}/interruptions", lambda _c: httpx.Response(200, json=[]))
            fake.on("GET", f"{base}/catalogs/{CATALOG}/categories", lambda _c, m=merchant: self._listing(m))
            fake.on("GET", f"{base}/catalogs/{CATALOG}/unsellableItems", lambda _c, m=merchant: self._unsellable(m))

    def _listing(self, merchant: str) -> httpx.Response:
        self.listings[merchant] += 1
        if merchant in self.mode["failListing"]:
            return httpx.Response(500, json={"code": "InternalError", "message": "Falha simulada na leitura do catálogo"})
        store = self.stores[merchant]
        categories = []
        for category in self.categories[merchant]:
            rows = []
            for stored in store.items.values():
                if stored["item"]["categoryId"] != category["id"]:
                    continue
                row = {k: v for k, v in stored["item"].items() if k != "categoryId"}
                row["name"] = stored["products"][0]["name"]
                if stored["optionGroups"]:
                    options = {o["id"]: o for o in stored["options"]}
                    row["optionGroups"] = [{**g, "options": [options[o["id"]] for o in g["options"]]} for g in stored["optionGroups"]]
                rows.append(row)
            categories.append({**category, "template": "DEFAULT", "items": rows})
        return httpx.Response(200, json=categories)

    def _unsellable(self, merchant: str) -> httpx.Response:
        store = self.stores[merchant]
        out = []
        for category in self.categories[merchant]:
            entries = [{"id": item_id, "productId": store.items[item_id]["item"]["productId"], "restrictions": [code]}
                       for item_id, code in self.restrictions[merchant].items()
                       if item_id in store.items and store.items[item_id]["item"]["categoryId"] == category["id"]]
            if entries or category["status"] != AVAILABLE:          # como o iFood: categoria sem nada a dizer não entra na lista
                out.append({"id": category["id"], "restrictions": ["CATEGORY_PAUSED"] if category["status"] != AVAILABLE else [], "unsellableItems": entries})
        return httpx.Response(200, json={"categories": out})

    # ------------------------------------------------------------------ transporte (assíncrono: permite atraso por loja)
    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for merchant in (M1, M2):
            if merchant in path and request.method == "GET" and path.endswith("/categories"):
                delay = self.mode["delayMs"].get(merchant, 0)
                if delay:
                    await asyncio.sleep(delay / 1000)
        merge_patch = request.method == "PATCH" and re.search(r"/items/[0-9a-f\-]{36}$", path) is not None       # PATCH /items/{id} (agenda)
        if merge_patch and self.mode["slowPatchMs"]:
            await asyncio.sleep(self.mode["slowPatchMs"] / 1000)
        if request.method == "PATCH" and path.endswith(("/items/status", "/options/status")):
            if self.mode["slowPatchMs"]:
                await asyncio.sleep(self.mode["slowPatchMs"] / 1000)
            if self.mode["failPatch"]:
                self.mode["failPatch"] -= 1
                return httpx.Response(500, json={"code": "InternalError", "message": "Falha simulada ao gravar"})
        for store in self.stores.values():
            store.lag = self.mode["lag"]
            store.merge_hook = (lambda item: item.__setitem__("price", {"value": 99.0})) if self.mode["mergeSideEffect"] else None
        if self.mode["ignoreWrites"] and request.method == "PATCH" and (path.endswith(("/items/status", "/options/status")) or merge_patch):
            snapshot = {merchant: copy.deepcopy(store.items) for merchant, store in self.stores.items()}
            response = self.fake(request)                          # registra a chamada e responde 200...
            for merchant, store in self.stores.items():
                store.items = snapshot[merchant]                   # ...mas o estado do iFood não muda
            return response
        response = self.fake(request)
        if request.method == "PATCH" and path.endswith("/items/status") and response.status_code == 200:
            # o iFood resolve a restrição "positiva" quando o item volta a ser vendável (a menos que o teste a deixe "presa")
            merchant = next((m for m in (M1, M2) if m in path), None)
            body = self.fake.calls[-1].body if self.fake.calls else {}
            if merchant and isinstance(body, dict) and body.get("status") == AVAILABLE and body.get("itemId") not in self.mode["stuck"]:
                self.restrictions[merchant].pop(body.get("itemId"), None)
        return response

    def writes(self) -> list[dict]:
        return [{"method": c.method, "path": c.path, "body": c.body} for c in self.fake.writes()]

    def state(self) -> dict:
        out = {}
        for merchant, store in self.stores.items():
            out[merchant] = {item_id: {"status": s["item"]["status"], "price": s["item"].get("price"), "shifts": s["item"].get("shifts"),
                                       "contextModifiers": s["item"].get("contextModifiers", []),
                                       "options": {o["id"]: o["status"] for o in s.get("options", [])}} for item_id, s in store.items.items()}
        return out


world = World()


def _admin(_request: Request) -> None:      # sessão simulada: sempre administrador (o e2e não testa login)
    return None


app = FastAPI(title="Portal e2e (iFood simulado)")
app.include_router(official_routes.build_router(_admin))
app.include_router(write_routes.build_write_router(_admin, actor_of=lambda _r: "e2e-admin", audit=AuditTrail(lambda: world.audit_media),
                                                   stage=lambda: "preview"))


@app.get("/api/session")
async def session() -> dict:
    return {"authenticated": True, "role": "admin", "identified": True, "identity": None}


@app.get("/api/v2/auth/config")
async def auth_config() -> dict:
    return {"enabled": False, "legacyLogin": True}


@app.get("/api/data")
async def data() -> dict:
    return {"hasData": False}


@app.post("/__e2e/reset")
async def reset() -> dict:
    world.reset()
    return {"ok": True}


@app.post("/__e2e/mode")
async def set_mode(request: Request) -> dict:
    body = await request.json()
    unknown = set(body) - set(world.mode)
    if unknown:
        raise HTTPException(400, f"modo desconhecido: {sorted(unknown)}")
    world.mode.update(body)
    return world.mode


@app.get("/__e2e/writes")
async def writes() -> list:
    return world.writes()


@app.get("/__e2e/state")
async def state() -> dict:
    return world.state()


@app.get("/__e2e/listings")
async def listings() -> dict:
    return world.listings


@app.get("/__e2e/audit")
async def audit_files() -> dict:
    return {"files": sorted(world.audit_media.objects)}


DIST = Path(os.environ.get("E2E_DIST") or ROOT / "dist").resolve()


@app.get("/{path:path}", include_in_schema=False)
async def frontend(path: str):
    if path.startswith(("api/", "__e2e/")):
        return JSONResponse({"detail": "Não encontrado."}, status_code=404)
    requested = (DIST / path).resolve()
    if path and requested.is_relative_to(DIST) and requested.is_file():
        return FileResponse(requested)
    return FileResponse(DIST / "index.html")
