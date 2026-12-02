"""Leitura do iFood (Merchant + Catalog v2) e normalização para o portal. SOMENTE LEITURA.

Endpoints (confirmados na documentação oficial; ver docs/ do relatório):
  GET /merchant/v1.0/merchants?page&size            GET /merchant/v1.0/merchants/{id}
  GET /merchant/v1.0/merchants/{id}/status          GET /merchant/v1.0/merchants/{id}/interruptions
  GET /catalog/v2.0/merchants/{id}/catalogs
  GET /catalog/v2.0/merchants/{id}/catalogs/{catalogId}/categories?include_items=true
  GET /catalog/v2.0/merchants/{id}/catalogs/{catalogId}/unsellableItems
  GET /catalog/v2.0/merchants/{id}/products
"""
from __future__ import annotations

import time
from typing import Any, Callable

from . import availability as av
from .api import IFoodApi
from .config import IFoodSettings
from .errors import IFoodError
from .events import emit

MAX_PAGES = 20
PAGE_SIZE = 100


def _list_of(payload: Any, *keys: str) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def _price(node: dict, context: str = "DEFAULT") -> float | None:
    for modifier in node.get("contextModifiers") or []:
        if isinstance(modifier, dict) and modifier.get("catalogContext") == context:
            value = (modifier.get("price") or {}).get("value") if isinstance(modifier.get("price"), dict) else None
            if value is not None:
                return _num(value)
    price = node.get("price")
    return _num(price.get("value") if isinstance(price, dict) else price)


def _num(value: Any) -> float | None:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _code_of(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return str(entry.get("code") or entry.get("restriction") or entry.get("type") or entry.get("reason") or "")
    return ""


class IFoodReader:
    def __init__(self, settings: IFoodSettings, api: IFoodApi, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.api = api
        self._clock = clock
        self._cache: dict[tuple, tuple[float, dict]] = {}

    # ------------------------------------------------------------------ guardas
    def ensure_allowed(self, merchant_id: str) -> str:
        mid = self.api.merchant_id(merchant_id)
        allowed = self.settings.allowed_merchants
        if allowed and mid not in allowed:
            raise IFoodError("not_allowed", "Esta loja não está liberada para consulta neste ambiente.")
        return mid

    # ------------------------------------------------------------------ conexão / lojas
    async def check_connection(self, *, force: bool = False) -> dict:
        token = await self.api.tokens.get(force=force)
        return {"connected": True, "expiresIn": token.expires_in,
                "tokenRequests": self.api.tokens.requests_made}

    async def list_merchants(self) -> list[dict]:
        seen: dict[str, dict] = {}
        for page in range(1, MAX_PAGES + 1):
            payload = await self.api.get("/merchant/v1.0/merchants", label="/merchant/v1.0/merchants",
                                         params={"page": page, "size": PAGE_SIZE})
            rows = _list_of(payload, "merchants", "content")
            new = 0
            for row in rows:
                if isinstance(row, dict) and row.get("id") and row["id"] not in seen:
                    seen[row["id"]] = {"id": row["id"], "name": row.get("name") or row.get("corporateName") or "Loja sem nome",
                                       "corporateName": row.get("corporateName", "")}
                    new += 1
            if len(rows) < PAGE_SIZE or new == 0:       # última página (ou API ignorou `page`)
                break
        merchants = list(seen.values())
        allowed = self.settings.allowed_merchants
        return [m for m in merchants if not allowed or m["id"].lower() in allowed]

    async def merchant_overview(self, merchant_id: str) -> dict:
        mid = self.ensure_allowed(merchant_id)
        base = f"/merchant/v1.0/merchants/{self.api.seg(mid)}"
        out: dict[str, Any] = {"merchantId": mid, "warnings": []}
        for key, suffix in (("details", ""), ("status", "/status"), ("interruptions", "/interruptions")):
            try:
                out[key] = await self.api.get(base + suffix, label=f"/merchant/v1.0/merchants/{{merchantId}}{suffix}")
            except IFoodError as error:
                if error.kind in ("auth", "config", "rate_limited") and key == "details":
                    raise
                out[key] = None
                out["warnings"].append(f"{key}: {error.kind}")
        out["interruptions"] = _list_of(out.get("interruptions"), "interruptions")
        out["storeReasons"] = av.store_reasons(out.get("status"), out["interruptions"])
        return out

    # ------------------------------------------------------------------ catálogo
    async def list_catalogs(self, merchant_id: str) -> list[dict]:
        mid = self.ensure_allowed(merchant_id)
        payload = await self.api.get(f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs",
                                     label="/catalog/v2.0/merchants/{merchantId}/catalogs")
        return [c for c in _list_of(payload, "catalogs") if isinstance(c, dict)]

    @staticmethod
    def _pick_catalog(catalogs: list[dict], catalog_id: str | None) -> dict:
        if not catalogs:
            raise IFoodError("not_found", "A loja não possui catálogo.")
        if catalog_id:
            for c in catalogs:
                if str(c.get("catalogId")) == catalog_id:
                    return c
            raise IFoodError("not_found", "Catálogo não encontrado para esta loja.")
        for c in catalogs:
            ctx = c.get("context") or c.get("catalogContext") or []
            ctx = [ctx] if isinstance(ctx, str) else ctx
            if "DEFAULT" in {str(x).upper() for x in ctx}:
                return c
        return catalogs[0]

    async def _unsellable(self, mid: str, catalog_id: str, warnings: list[str]) -> dict[str, list[dict]] | None:
        try:
            payload = await self.api.get(
                f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs/{self.api.seg(catalog_id)}/unsellableItems",
                label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/unsellableItems")
        except IFoodError as error:
            if error.kind in ("auth", "config", "rate_limited"):
                raise
            warnings.append(f"unsellableItems indisponível ({error.kind}); motivos deduzidos dos status")
            return None
        result: dict[str, list[dict]] = {}
        for category in _list_of(payload, "categories"):
            if not isinstance(category, dict):
                continue
            for item in _list_of(category, "unsellableItems"):
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or item.get("itemId") or "")
                codes = [_code_of(r) for r in _list_of(item, "restrictions")]
                codes += [_code_of(r) for r in _list_of(category, "restrictions")]   # restrições herdadas da categoria
                if item_id:
                    result[item_id] = [av.describe_code(c) for c in dict.fromkeys(c for c in codes if c)]
        return result

    async def _product_names(self, mid: str, warnings: list[str]) -> dict[str, str]:
        try:
            payload = await self.api.get(f"/catalog/v2.0/merchants/{self.api.seg(mid)}/products",
                                         label="/catalog/v2.0/merchants/{merchantId}/products")
        except IFoodError as error:
            if error.kind in ("auth", "config", "rate_limited"):
                raise
            warnings.append(f"nomes de produto indisponíveis ({error.kind})")
            return {}
        return {str(p.get("id")): p["name"] for p in _list_of(payload, "products", "content")
                if isinstance(p, dict) and p.get("id") and p.get("name")}

    async def catalog_snapshot(self, merchant_id: str, *, catalog_id: str | None = None, refresh: bool = False) -> dict:
        mid = self.ensure_allowed(merchant_id)
        key = (mid, catalog_id or "")
        cached = self._cache.get(key)
        ttl = self.settings.snapshot_ttl
        if cached and not refresh and ttl > 0 and self._clock() - cached[0] < ttl:
            return {**cached[1], "cached": True}

        warnings: list[str] = []
        catalogs = await self.list_catalogs(mid)
        catalog = self._pick_catalog(catalogs, catalog_id)
        cid = str(catalog.get("catalogId") or "")
        if not cid:
            raise IFoodError("invalid_response", "Catálogo sem catalogId na resposta do iFood.")
        payload = await self.api.get(
            f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs/{self.api.seg(cid)}/categories",
            label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories", params={"include_items": "true"})
        categories = [c for c in _list_of(payload, "categories") if isinstance(c, dict)]
        unsellable = await self._unsellable(mid, cid, warnings)
        needs_names = any(not self._embedded_name(i) for c in categories for i in _list_of(c, "items") if isinstance(i, dict))
        names = await self._product_names(mid, warnings) if needs_names else {}

        snapshot = self._normalize(mid, catalog, categories, unsellable, names)
        snapshot["warnings"] = warnings
        snapshot["cached"] = False
        emit("ifood_catalog_snapshot", categories=len(categories), items=snapshot["summary"]["items"],
             unavailable=snapshot["summary"]["unavailableItems"], warnings=len(warnings))
        self._cache[key] = (self._clock(), snapshot)
        return snapshot

    @staticmethod
    def _embedded_name(item: dict) -> str | None:
        products = item.get("products") or []
        return (item.get("name") or (item.get("product") or {}).get("name")
                or (products[0].get("name") if products and isinstance(products[0], dict) else None) or item.get("itemName"))

    def _normalize(self, mid: str, catalog: dict, categories: list[dict], unsellable: dict[str, list[dict]] | None,
                   names: dict[str, str]) -> dict:
        items_out: list[dict] = []
        for category in categories:
            for item in _list_of(category, "items"):
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or item.get("itemId") or "")
                status = av.effective_status(item)
                if unsellable is not None:
                    reasons, source = (unsellable.get(item_id, []), "ifood")
                else:
                    reasons, source = (av.derive_reasons(category, item), "derived")
                groups = []
                for group in _list_of(item, "optionGroups"):
                    if not isinstance(group, dict):
                        continue
                    options = []
                    for opt in _list_of(group, "options"):
                        if isinstance(opt, dict):
                            o_status = av.effective_status(opt)
                            options.append({"id": opt.get("id"), "productId": opt.get("productId"),
                                            "name": opt.get("name") or names.get(str(opt.get("productId"))),
                                            "status": o_status, "available": av.is_available(o_status) if o_status else None,
                                            "price": _price(opt)})
                    groups.append({"id": group.get("id"), "name": group.get("name"), "status": group.get("status"),
                                   "options": options, "pausedOptions": sum(1 for o in options if o["available"] is False)})
                product_id = item.get("productId") or ((item.get("products") or [{}])[0] or {}).get("id")
                kind = av.primary_kind(reasons)
                contexts = av.context_statuses(item)
                items_out.append({
                    "id": item_id or None, "productId": product_id, "externalCode": item.get("externalCode"),
                    "name": self._embedded_name(item) or names.get(str(product_id)) or None,
                    "categoryId": category.get("id"), "categoryName": category.get("name") or "Sem categoria",
                    "status": status, "available": (av.is_available(status) and not reasons) if status else (not reasons),
                    "price": _price(item), "contexts": contexts,
                    "partialContexts": len(set(contexts.values())) > 1,
                    "availability": kind, "reasons": reasons, "reasonsSource": source, "optionGroups": groups,
                })
        by_kind = {k: 0 for k in (av.AVAILABLE, *av.PRECEDENCE)}
        for i in items_out:
            by_kind[i["availability"]] += 1
        unavailable = [i for i in items_out if i["availability"] != av.AVAILABLE]
        return {
            "merchantId": mid,
            "catalog": {"catalogId": catalog.get("catalogId"), "context": catalog.get("context") or catalog.get("catalogContext"),
                        "status": catalog.get("status")},
            "summary": {"categories": len(categories), "items": len(items_out), "unavailableItems": len(unavailable),
                        "byAvailability": by_kind,
                        "pausedOptions": sum(g["pausedOptions"] for i in items_out for g in i["optionGroups"]),
                        "itemsWithChannelDivergence": sum(1 for i in items_out if i["partialContexts"])},
            "items": items_out,
        }


def snapshot_rows(snapshot: dict, merchant_name: str) -> list[dict]:
    """Linhas no layout do portal (CSV_HEADERS) + motivo — para COMPARAR com a fonte atual (PostgreSQL) sem substituí-la."""
    rows = []
    for i in snapshot["items"]:
        rows.append({"lojasSimpleName": merchant_name, "categoriesName": i["categoryName"],
                     "rowsName": i["name"] or f"(produto {i['productId']})",
                     "status": "Ativo" if i["availability"] == av.AVAILABLE else "Pausado",
                     "priceValue": "" if i["price"] is None else f"{i['price']:.2f}".replace(".", ","),
                     "motivo": i["availability"], "codigos": ";".join(r["code"] for r in i["reasons"])})
    return rows
