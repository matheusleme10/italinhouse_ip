"""Rotas administrativas de LEITURA da integração oficial (`/api/ifood/official/*`); as escritas de homologação ficam em routes_write.py.

A autorização é injetada (`require_admin`) e roda ANTES de qualquer acesso ao iFood. Nenhum token, credencial ou
corpo bruto é devolvido. Respostas com `Cache-Control: no-store`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response

from . import runtime as rt_mod
from .errors import IFoodError
from .events import emit


def _fail(error: IFoodError) -> HTTPException:
    headers = {"Retry-After": str(max(1, int(error.retry_after or 1)))} if error.kind == "rate_limited" else None
    return HTTPException(status_code=error.http_status, detail=error.as_detail(), headers=headers)


def build_router(require_admin: Callable[[Request], None]) -> APIRouter:
    router = APIRouter(prefix="/api/ifood/official", tags=["ifood-oficial"])

    def guard(request: Request, response: Response, route: str):
        require_admin(request)                                  # 401/403 antes de qualquer chamada externa
        response.headers["Cache-Control"] = "no-store"
        emit("ifood_official_read", route=route)
        try:
            return rt_mod.get_runtime()
        except IFoodError as error:
            raise _fail(error) from error

    @router.get("/status")
    async def status(request: Request, response: Response) -> dict:
        rt = guard(request, response, "status")
        s = rt.settings
        return {"configured": s.configured, "baseHost": urlparse(s.base_url).hostname,
                "allowedMerchants": len(s.allowed_merchants), "restrictedToAllowlist": bool(s.allowed_merchants),
                "writesEnabled": s.writes_enabled, "mode": "homologation" if s.writes_enabled else "read_only",
                "token": rt.tokens.status()}

    @router.get("/auth-check")
    async def auth_check(request: Request, response: Response, force: bool = False) -> dict:
        rt = guard(request, response, "auth-check")
        try:
            info = await rt.reader.check_connection(force=force)
        except IFoodError as error:
            raise _fail(error) from error
        expires = datetime.now(timezone.utc) + timedelta(seconds=info["expiresIn"])
        return {"connected": True, "expiresIn": info["expiresIn"], "expiresAt": expires.isoformat(),
                "tokenRequests": info["tokenRequests"]}

    @router.get("/merchants")
    async def merchants(request: Request, response: Response) -> dict:
        rt = guard(request, response, "merchants")
        try:
            return {"merchants": await rt.reader.list_merchants()}
        except IFoodError as error:
            raise _fail(error) from error

    @router.get("/merchants/{merchant_id}")
    async def merchant(merchant_id: str, request: Request, response: Response) -> dict:
        rt = guard(request, response, "merchant")
        try:
            return await rt.reader.merchant_overview(merchant_id)
        except IFoodError as error:
            raise _fail(error) from error

    @router.get("/merchants/{merchant_id}/catalogs")
    async def catalogs(merchant_id: str, request: Request, response: Response) -> dict:
        rt = guard(request, response, "catalogs")
        try:
            return {"catalogs": await rt.reader.list_catalogs(merchant_id)}
        except IFoodError as error:
            raise _fail(error) from error

    @router.get("/merchants/{merchant_id}/catalog")
    async def catalog(merchant_id: str, request: Request, response: Response, catalogId: str | None = None,
                      onlyUnavailable: bool = False, refresh: bool = False) -> dict:
        rt = guard(request, response, "catalog")
        try:
            snapshot = await rt.reader.catalog_snapshot(merchant_id, catalog_id=catalogId, refresh=refresh)
        except IFoodError as error:
            raise _fail(error) from error
        if onlyUnavailable:
            snapshot = {**snapshot, "items": [i for i in snapshot["items"] if i["availability"] != "available"]}
        return snapshot

    @router.get("/merchants/{merchant_id}/catalog/diagnostics")
    async def catalog_diagnostics(merchant_id: str, request: Request, response: Response, catalogId: str | None = None) -> dict:
        """Somente leitura: separa "catálogo vazio" de "falha de leitura" e mostra a ESTRUTURA (nunca valores) das respostas."""
        rt = guard(request, response, "catalog-diagnostics")
        try:
            return await rt.reader.catalog_diagnostics(merchant_id, catalog_id=catalogId)
        except IFoodError as error:
            raise _fail(error) from error

    return router
