"""Rotas administrativas da HOMOLOGAÇÃO do Catalog (`/api/ifood/official/homologation/*`).

Escritas SÓ na loja de teste (ver `homologation.py` para a ordem das travas). Aqui valem, além disso:
  * `require_admin` roda ANTES de ler o corpo (nada de 422 antes do 401/403);
  * o corpo é lido e validado manualmente (JSON inválido -> 400 em português, sem vazar detalhes);
  * toda resposta tem `Cache-Control: no-store`; nenhum token/credencial é devolvido;
  * erros do iFood chegam à tela com código, mensagem e o registro da operação (`operation`) — nunca silenciados.
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request, Response

from .. import hosting
from . import runtime as rt_mod
from .audit import AuditTrail
from .errors import IFoodError
from .homologation import CONFIRM_HEADER, Homologation, WriteContext
from .routes import _fail

MAX_BODY_BYTES = 512 * 1024


async def _read_json(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail={"code": "validation", "message": "Requisição grande demais."})
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail={"code": "validation", "message": "JSON inválido na requisição ao portal."}) from None


async def _run(awaitable: Awaitable[Any]) -> Any:
    try:
        return await awaitable
    except IFoodError as error:
        raise _fail(error) from error


def build_write_router(require_admin: Callable[[Request], None], *, actor_of: Callable[[Request], str], audit: AuditTrail,
                       stage: Callable[[], str] = hosting.deployment_stage) -> APIRouter:
    router = APIRouter(prefix="/api/ifood/official/homologation", tags=["ifood-homologacao"])

    def guard(request: Request, response: Response) -> tuple[Homologation, WriteContext]:
        require_admin(request)                                        # 401/403 antes de ler o corpo ou tocar o iFood
        response.headers["Cache-Control"] = "no-store"
        try:
            rt = rt_mod.get_runtime()
        except IFoodError as error:
            raise _fail(error) from error
        ctx = WriteContext(actor=actor_of(request), confirmation=request.headers.get(CONFIRM_HEADER))
        return Homologation(rt.settings, rt.api, rt.reader, audit, stage=stage), ctx

    # ------------------------------------------------------------------ estado e auditoria
    @router.get("/status")
    async def status(request: Request, response: Response, merchantId: str | None = None) -> dict:
        svc, _ = guard(request, response)
        state = svc.guard_state(merchantId)
        state["auditStorage"] = audit.storage_available()
        return state

    @router.get("/audit")
    async def audit_list(request: Request, response: Response, limit: int = 50) -> dict:
        guard(request, response)
        return {"records": await audit.recent(limit)}

    # ------------------------------------------------------------------ leituras de apoio (sem confirmação de escrita)
    @router.get("/merchants/{merchant_id}/items/{item_id}")
    async def item_flat(merchant_id: str, item_id: str, request: Request, response: Response) -> dict:
        svc, _ = guard(request, response)
        return await _run(svc.get_item(merchant_id, item_id))

    @router.get("/merchants/{merchant_id}/batch/{batch_id}")
    async def batch_status(merchant_id: str, batch_id: str, request: Request, response: Response) -> dict:
        svc, _ = guard(request, response)
        return await _run(svc.batch_status(merchant_id, batch_id))

    @router.get("/merchants/{merchant_id}/interruptions")
    async def interruptions(merchant_id: str, request: Request, response: Response) -> dict:
        svc, _ = guard(request, response)
        return {"interruptions": await _run(svc.interruptions(merchant_id))}

    @router.get("/merchants/{merchant_id}/opening-hours")
    async def opening_hours(merchant_id: str, request: Request, response: Response) -> dict:
        svc, _ = guard(request, response)
        return {"openingHours": await _run(svc.opening_hours(merchant_id))}

    # ------------------------------------------------------------------ escritas: Catalog
    @router.post("/merchants/{merchant_id}/catalogs/{catalog_id}/categories")
    async def create_category(merchant_id: str, catalog_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.create_category(ctx, merchant_id, catalog_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/catalogs/{catalog_id}/categories/{category_id}")
    async def update_category(merchant_id: str, catalog_id: str, category_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.update_category(ctx, merchant_id, catalog_id, category_id, await _read_json(request)))

    @router.put("/merchants/{merchant_id}/items")
    async def upsert_item(merchant_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.upsert_item(ctx, merchant_id, await _read_json(request)))

    @router.post("/merchants/{merchant_id}/items/languages")
    async def upsert_languages(merchant_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.upsert_languages(ctx, merchant_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/items/{item_id}/price")
    async def item_price(merchant_id: str, item_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.set_item_price(ctx, merchant_id, item_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/items/{item_id}/status")
    async def item_status(merchant_id: str, item_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.set_item_status(ctx, merchant_id, item_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/items/{item_id}/schedule")
    async def item_schedule(merchant_id: str, item_id: str, request: Request, response: Response) -> dict:
        """Agenda de disponibilidade do produto (corpo: `{shifts: [...]}`); o PATCH enviado ao iFood leva SOMENTE `shifts`."""
        svc, ctx = guard(request, response)
        return await _run(svc.set_item_schedule(ctx, merchant_id, item_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/options/{option_id}/price")
    async def option_price(merchant_id: str, option_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.set_option_price(ctx, merchant_id, option_id, await _read_json(request)))

    @router.patch("/merchants/{merchant_id}/options/{option_id}/status")
    async def option_status(merchant_id: str, option_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.set_option_status(ctx, merchant_id, option_id, await _read_json(request)))

    @router.post("/merchants/{merchant_id}/availability/{kind}/{entity_id}")
    async def change_availability(merchant_id: str, kind: str, entity_id: str, request: Request, response: Response) -> dict:
        """Pausar/reativar pela listagem (corpo: `{action, scope, itemId?, catalogId?}`); o PATCH é montado no servidor."""
        svc, ctx = guard(request, response)
        return await _run(svc.change_availability(ctx, merchant_id, kind, entity_id, await _read_json(request)))

    @router.post("/merchants/{merchant_id}/batch/{kind}")
    async def batch_update(merchant_id: str, kind: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.batch_update(ctx, merchant_id, kind, await _read_json(request)))

    @router.post("/merchants/{merchant_id}/error-scenarios/{name}")
    async def scenario(merchant_id: str, name: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.run_scenario(ctx, merchant_id, name, await _read_json(request)))

    # ------------------------------------------------------------------ escritas: Merchant
    @router.post("/merchants/{merchant_id}/interruptions")
    async def create_interruption(merchant_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.create_interruption(ctx, merchant_id, await _read_json(request)))

    @router.delete("/merchants/{merchant_id}/interruptions/{interruption_id}")
    async def delete_interruption(merchant_id: str, interruption_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.delete_interruption(ctx, merchant_id, interruption_id))

    @router.put("/merchants/{merchant_id}/opening-hours")
    async def put_opening_hours(merchant_id: str, request: Request, response: Response) -> dict:
        svc, ctx = guard(request, response)
        return await _run(svc.put_opening_hours(ctx, merchant_id, await _read_json(request)))

    return router
