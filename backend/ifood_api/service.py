"""Leitura do iFood (Merchant + Catalog v2) e normalização para o portal. SOMENTE LEITURA.

Endpoints (confirmados na documentação oficial; ver docs/ do relatório):
  GET /merchant/v1.0/merchants?page&size            GET /merchant/v1.0/merchants/{id}
  GET /merchant/v1.0/merchants/{id}/status          GET /merchant/v1.0/merchants/{id}/interruptions
  GET /catalog/v2.0/merchants/{id}/catalogs
  GET /catalog/v2.0/merchants/{id}/catalogs/{catalogId}/categories?includeItems=true
  GET /catalog/v2.0/merchants/{id}/categories/{categoryId}/items          (verificação por categoria)
  GET /catalog/v2.0/merchants/{id}/catalogs/{catalogId}/unsellableItems
  GET /catalog/v2.0/merchants/{id}/products

ATENÇÃO (causa do "3 categorias e 0 itens"): no OpenAPI oficial do Catalog v2 o parâmetro atual é `includeItems`;
`include_items` está DEPRECATED. Enviando só o antigo, o iFood devolve as categorias SEM os itens.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from . import availability as av
from .api import IFoodApi
from .catalog_model import shifts_view
from .config import IFoodSettings
from .errors import IFoodError
from .events import emit

MAX_PAGES = 20
PAGE_SIZE = 100
MAX_CATEGORY_FALLBACK = 40                       # teto de consultas por categoria (protege o rate limit)
INCLUDE_ITEMS_PARAM = "includeItems"             # `include_items` está deprecated no OpenAPI do iFood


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


def _options_of(group: dict) -> list[dict]:
    raw = group.get("options")
    return [o for o in ([raw] if isinstance(raw, dict) else _list_of(group, "options")) if isinstance(o, dict)]   # o OpenAPI descreve `options` sem `type: array`


def needs_status_confirmation(categories: list[dict]) -> bool:
    """A listagem embutida precisa ser confirmada pela listagem por categoria (que traz `status` e `contextModifiers` do item,
    como o `/flat`) quando NENHUM item traz `contextModifiers` (não dá para ver o status por canal) ou algum item vem sem `status`."""
    items = [i for c in categories for i in _list_of(c, "items") if isinstance(i, dict)]
    return bool(items) and (any(not i.get("status") for i in items) or not any("contextModifiers" in i for i in items))


def merge_bundle_status(category: dict, bundle: dict) -> int:
    """Completa, nos itens/grupos/complementos da categoria, SÓ os campos de status que a listagem embutida não trouxe, com os
    de `GET /categories/{id}/items`. Nunca sobrescreve o que veio embutido. Devolve quantos itens foram completados."""
    raw_items = {str(i.get("id")): i for i in _list_of(bundle, "items") if isinstance(i, dict) and i.get("id")}
    raw_groups = {str(g.get("id")): g for g in _list_of(bundle, "optionGroups") if isinstance(g, dict) and g.get("id")}
    raw_options = {str(o.get("id")): o for o in _list_of(bundle, "options") if isinstance(o, dict) and o.get("id")}

    def fill(target: dict, raw: dict | None) -> bool:
        changed = False
        if raw is None:
            return changed
        if not target.get("status") and raw.get("status"):
            target["status"], changed = raw["status"], True
        if "contextModifiers" not in target and "contextModifiers" in raw:
            target["contextModifiers"], changed = raw["contextModifiers"], True
        return changed

    merged = 0
    for item in _list_of(category, "items"):
        if not isinstance(item, dict):
            continue
        if fill(item, raw_items.get(str(item.get("id") or item.get("itemId") or ""))):
            item["statusFrom"] = "category_items"
            merged += 1
        for group in _list_of(item, "optionGroups"):
            if isinstance(group, dict):
                fill(group, raw_groups.get(str(group.get("id"))))
                for option in _options_of(group):
                    fill(option, raw_options.get(str(option.get("id"))))
    return merged


def bundle_to_items(bundle: Any) -> list[dict]:
    """Converte o pacote "flat" do iFood (`GET /categories/{id}/items`: {items, products, optionGroups, options}) no mesmo
    formato dos itens embutidos em `categories?includeItems=true` (nome/descrição do produto + grupos com opções)."""
    if not isinstance(bundle, dict):
        return []
    products = {str(p.get("id")): p for p in _list_of(bundle, "products") if isinstance(p, dict) and p.get("id")}
    options = {str(o.get("id")): o for o in _list_of(bundle, "options") if isinstance(o, dict) and o.get("id")}
    groups = {str(g.get("id")): g for g in _list_of(bundle, "optionGroups") if isinstance(g, dict) and g.get("id")}
    out: list[dict] = []
    for item in _list_of(bundle, "items"):
        if not isinstance(item, dict):
            continue
        product = products.get(str(item.get("productId"))) or {}
        item_groups = []
        for relation in _list_of(product, "optionGroups"):
            group = groups.get(str((relation or {}).get("id"))) if isinstance(relation, dict) else None
            if not group:
                continue
            opts = []
            for option_id in group.get("optionIds") or []:
                option = options.get(str(option_id))
                if option:
                    opt_product = products.get(str(option.get("productId"))) or {}
                    opts.append({**option, "name": opt_product.get("name") or option.get("name")})
            item_groups.append({**group, "min": relation.get("min", group.get("min")), "max": relation.get("max", group.get("max")),
                                "options": opts})
        out.append({**item, "name": product.get("name") or item.get("name"), "description": product.get("description"),
                    "optionGroups": item_groups})
    return out


def shape_of(value: Any, depth: int = 0) -> Any:
    """Estrutura (só nomes de campos, tipos e contagens — NUNCA valores) para diagnosticar o formato real da resposta."""
    if isinstance(value, dict):
        if depth >= 3:
            return {"type": "object", "keys": sorted(value)[:30]}
        return {k: shape_of(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        return {"type": "list", "length": len(value), "sample": shape_of(value[0], depth + 1) if value else None}
    return type(value).__name__ if value is not None else "null"


class IFoodReader:
    def __init__(self, settings: IFoodSettings, api: IFoodApi, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.api = api
        self._clock = clock
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self._epoch = 0                                 # sobe a cada invalidação: leitura iniciada antes de uma escrita não entra no cache

    def invalidate(self, merchant_id: str | None = None) -> int:
        """Descarta os snapshots em cache (da loja, ou todos). Chamado após QUALQUER escrita no iFood, com ou sem sucesso:
        o estado remoto pode ter mudado e o painel não pode continuar mostrando a leitura anterior."""
        try:
            mid = self.api.merchant_id(merchant_id) if merchant_id else None
        except IFoodError:
            mid = None
        keys = [k for k in self._cache if mid is None or k[0] == mid]
        for key in keys:
            self._cache.pop(key, None)
        self._epoch += 1
        return len(keys)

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

    async def _unsellable(self, mid: str, catalog_id: str, warnings: list[str]) -> av.UnsellableIndex | None:
        """Restrições oficiais (só evidência POSITIVA de que algo não é vendável). `None` = a lista não pôde ser lida."""
        try:
            payload = await self.api.get(
                f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs/{self.api.seg(catalog_id)}/unsellableItems",
                label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/unsellableItems")
        except IFoodError as error:
            if error.kind in ("auth", "config", "rate_limited"):
                raise
            warnings.append(f"unsellableItems indisponível ({error.kind}); a classificação usa somente os status informados pelo iFood")
            return None
        return av.UnsellableIndex(payload)

    async def _confirm_status(self, mid: str, categories: list[dict], warnings: list[str]) -> tuple[int, int]:
        """Completa o status por canal via `GET /categories/{id}/items` quando a listagem embutida não o traz.
        Devolve (itens completados, categorias que responderam)."""
        merged = answered = 0
        for category in [c for c in categories if c.get("id") and _list_of(c, "items")][:MAX_CATEGORY_FALLBACK]:
            try:
                bundle = await self.api.get(f"/catalog/v2.0/merchants/{self.api.seg(mid)}/categories/{self.api.seg(category['id'])}/items",
                                            label="/catalog/v2.0/merchants/{merchantId}/categories/{categoryId}/items", allow_404=True)
            except IFoodError as error:
                if error.kind in ("auth", "config", "rate_limited"):
                    raise
                warnings.append(f"confirmação de status por categoria indisponível ({error.kind})")
                continue
            if isinstance(bundle, dict):
                answered += 1
                merged += merge_bundle_status(category, bundle)
        if not answered:
            warnings.append("O iFood não trouxe o status por canal (ex.: DEFAULT) na listagem e a confirmação por categoria não respondeu: "
                            "o status por canal pode não estar refletido. Confira o item com a consulta individual (/items/{id}/flat).")
        return merged, answered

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

    async def _fill_items_per_category(self, mid: str, categories: list[dict], warnings: list[str]) -> tuple[str, bool]:
        """Confirma os itens categoria a categoria (`GET /categories/{id}/items`). Devolve (origem, houve_falha)."""
        failed, found = False, 0
        targets = [c for c in categories if c.get("id")][:MAX_CATEGORY_FALLBACK]
        if len(categories) > MAX_CATEGORY_FALLBACK:
            warnings.append(f"verificação por categoria limitada às {MAX_CATEGORY_FALLBACK} primeiras categorias")
        for category in targets:
            try:
                bundle = await self.api.get(f"/catalog/v2.0/merchants/{self.api.seg(mid)}/categories/{self.api.seg(category['id'])}/items",
                                            label="/catalog/v2.0/merchants/{merchantId}/categories/{categoryId}/items", allow_404=True)
            except IFoodError as error:
                if error.kind in ("auth", "config", "rate_limited"):
                    raise
                failed = True
                warnings.append(f"itens da categoria indisponíveis ({error.kind})")
                continue
            items = bundle_to_items(bundle)
            if items:
                category["items"] = items
                found += len(items)
        return ("per_category" if found else "none"), failed

    @staticmethod
    def _diagnosis(categories: int, items: int, source: str, failed: bool) -> dict:
        """Separa "catálogo vazio" de "falha na leitura" (a UI mostra a mensagem em vez de uma tabela vazia sem explicação)."""
        if items:
            message = ("Itens lidos do iFood." if source == "embedded"
                       else "Os itens não vieram embutidos nas categorias e foram lidos categoria por categoria.")
            return {"verdict": "has_items", "itemsSource": source, "readOk": True, "message": message}
        if not categories:
            return {"verdict": "no_categories", "itemsSource": "none", "readOk": True, "message": "O catálogo não possui categorias."}
        if failed:
            return {"verdict": "read_error", "itemsSource": source, "readOk": False,
                    "message": "Não foi possível confirmar os itens: a leitura por categoria falhou. Tente novamente ou rode o diagnóstico."}
        return {"verdict": "empty_catalog", "itemsSource": source, "readOk": True,
                "message": ("O iFood confirmou categorias sem nenhum item (listagem embutida e listagem por categoria vazias). "
                            "Não é falha de leitura: cadastre itens na loja de teste (PUT /items).")}

    async def catalog_diagnostics(self, merchant_id: str, *, catalog_id: str | None = None) -> dict:
        """Diagnóstico SOMENTE LEITURA do formato real das respostas. Devolve contagens e a ESTRUTURA (nomes de campos),
        nunca valores. Compara `includeItems` (atual) com `include_items` (deprecated) e com a listagem por categoria."""
        mid = self.ensure_allowed(merchant_id)
        steps: list[dict] = []
        failed = object()

        async def probe(name: str, path: str, label: str, params: dict | None = None):
            try:
                return await self.api.get(path, label=label, params=params)
            except IFoodError as error:
                if error.kind in ("auth", "config", "rate_limited"):
                    raise
                steps.append({"name": name, "ok": False, "error": error.kind, "upstreamStatus": error.upstream_status,
                              "message": error.message})
                return failed

        catalogs = await self.list_catalogs(mid)
        catalog = self._pick_catalog(catalogs, catalog_id)
        cid = str(catalog.get("catalogId") or "")
        if not cid:
            raise IFoodError("invalid_response", "Catálogo sem catalogId na resposta do iFood.")
        steps.append({"name": "catalogs", "ok": True, "count": len(catalogs), "shape": shape_of(catalogs[:1])})
        cat_path = f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs/{self.api.seg(cid)}/categories"
        cat_label = "/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories"

        counts: dict[str, int | None] = {}
        categories_for_items: list[dict] = []
        for name, param in (("categories?includeItems=true", "includeItems"), ("categories?include_items=true (deprecated)", "include_items")):
            payload = await probe(name, cat_path, cat_label, {param: "true"})
            if payload is failed:
                counts[param] = None
                continue
            cats = [c for c in _list_of(payload, "categories") if isinstance(c, dict)]
            total = sum(len(_list_of(c, "items")) for c in cats)
            counts[param] = total
            if param == "includeItems":
                categories_for_items = cats
            steps.append({"name": name, "ok": True, "categories": len(cats), "items": total,
                          "payloadType": type(payload).__name__, "shape": shape_of(cats[:1])})

        per_category_total = 0
        for category in [c for c in categories_for_items if c.get("id")][:5]:
            bundle = await probe(f"categories/{{id}}/items ({str(category.get('name') or '')[:30]})",
                                 f"/catalog/v2.0/merchants/{self.api.seg(mid)}/categories/{self.api.seg(category['id'])}/items",
                                 "/catalog/v2.0/merchants/{merchantId}/categories/{categoryId}/items")
            if bundle is failed:
                continue
            n = len(bundle_to_items(bundle))
            per_category_total += n
            steps.append({"name": f"categories/{{id}}/items ({str(category.get('name') or '')[:30]})", "ok": True, "items": n,
                          "shape": shape_of(bundle)})

        products = await probe("products", f"/catalog/v2.0/merchants/{self.api.seg(mid)}/products", "/catalog/v2.0/merchants/{merchantId}/products")
        product_count = None if products is failed else len(_list_of(products, "products", "content"))
        if products is not failed:
            steps.append({"name": "products", "ok": True, "count": product_count, "shape": shape_of(products if isinstance(products, dict) else products[:1])})

        if counts.get("includeItems"):
            verdict, message = "ok", "A leitura com includeItems devolve itens: o catálogo está sendo lido corretamente."
        elif per_category_total:
            verdict, message = "items_not_embedded", "Os itens existem, mas não vêm embutidos nas categorias; o portal usa a listagem por categoria."
        elif counts.get("include_items"):
            verdict, message = "legacy_param_only", "Somente o parâmetro deprecated include_items devolveu itens."
        elif product_count:
            verdict, message = "products_without_items", ("Há produtos cadastrados, mas nenhum item vinculado às categorias; "
                                                          "produtos só são vendáveis dentro de um item (PUT /items).")
        elif counts.get("includeItems") is None:
            verdict, message = "read_error", "A leitura das categorias falhou: veja os passos abaixo."
        elif any(counts.get(k) == 0 for k in counts) and categories_for_items:
            verdict, message = "empty_catalog", "O iFood confirmou categorias sem itens por todos os caminhos de leitura: o catálogo da loja está vazio."
        else:
            verdict, message = "no_categories", "O catálogo não possui categorias."
        emit("ifood_catalog_diagnostics", verdict=verdict, categories=len(categories_for_items), steps=len(steps))
        return {"merchantId": mid, "catalogId": cid, "verdict": verdict, "message": message, "steps": steps}

    async def catalog_snapshot(self, merchant_id: str, *, catalog_id: str | None = None, refresh: bool = False) -> dict:
        mid = self.ensure_allowed(merchant_id)
        key = (mid, catalog_id or "")
        cached = self._cache.get(key)
        ttl = self.settings.snapshot_ttl
        if cached and not refresh and ttl > 0 and self._clock() - cached[0] < ttl:
            return {**cached[1], "cached": True}

        epoch = self._epoch
        warnings: list[str] = []
        catalogs = await self.list_catalogs(mid)
        catalog = self._pick_catalog(catalogs, catalog_id)
        cid = str(catalog.get("catalogId") or "")
        if not cid:
            raise IFoodError("invalid_response", "Catálogo sem catalogId na resposta do iFood.")
        payload = await self.api.get(
            f"/catalog/v2.0/merchants/{self.api.seg(mid)}/catalogs/{self.api.seg(cid)}/categories",
            label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories", params={INCLUDE_ITEMS_PARAM: "true"})
        categories = [c for c in _list_of(payload, "categories") if isinstance(c, dict)]
        items_source, fallback_failed = "embedded", False
        if categories and not any(_list_of(c, "items") for c in categories):
            # Nenhum item veio embutido: confirma categoria a categoria antes de concluir que o catálogo está vazio.
            items_source, fallback_failed = await self._fill_items_per_category(mid, categories, warnings)
        confirmed = answered = 0
        if items_source == "embedded" and needs_status_confirmation(categories):
            # A listagem embutida não mostra o status por canal (ou itens vieram sem status): usa a listagem por categoria,
            # que traz `status` e `contextModifiers` como o /flat. Evita classificar como disponível o que não foi visto.
            confirmed, answered = await self._confirm_status(mid, categories, warnings)
        unsellable = await self._unsellable(mid, cid, warnings)
        needs_names = any(not self._embedded_name(i) for c in categories for i in _list_of(c, "items") if isinstance(i, dict))
        names = await self._product_names(mid, warnings) if needs_names else {}

        snapshot = self._normalize(mid, catalog, categories, unsellable, names)
        snapshot["diagnosis"] = self._diagnosis(len(categories), snapshot["summary"]["items"], items_source, fallback_failed)
        snapshot["reconciliation"] = self._reconcile(snapshot, unsellable, confirmed, answered, warnings)
        snapshot["warnings"] = warnings
        snapshot["cached"] = False
        snapshot["fetchedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        emit("ifood_catalog_snapshot", categories=len(categories), items=snapshot["summary"]["items"],
             unavailable=snapshot["summary"]["unavailableItems"], warnings=len(warnings))
        if epoch == self._epoch:                         # uma escrita durante a leitura invalida este resultado: não o guarda em cache
            self._cache[key] = (self._clock(), snapshot)
        return snapshot

    @staticmethod
    def _reconcile(snapshot: dict, unsellable: av.UnsellableIndex | None, confirmed: int, answered: int, warnings: list[str]) -> dict:
        """Confere se os IDs de `unsellableItems` casam com a listagem e se todo item tem status. Desencontros viram aviso."""
        info = unsellable.reconciliation() if unsellable is not None else {
            "unsellableEntries": 0, "matchedEntries": 0, "matchedByProduct": 0, "unmatchedEntries": [], "unmatchedCategories": []}
        no_status = [i["id"] for i in snapshot["items"] if not i["status"]]
        info.update(unsellableRead=unsellable is not None, itemsWithoutStatus=len(no_status),
                    statusConfirmedPerCategory=confirmed, categoriesConfirmed=answered)
        if info["unmatchedEntries"]:
            warnings.append(f"{len(info['unmatchedEntries'])} entrada(s) de unsellableItems não correspondem a nenhum item listado "
                            "(IDs divergentes entre as consultas do iFood); confira os IDs antes de confiar nessa lista.")
        if info["unmatchedCategories"]:
            warnings.append(f"{len(info['unmatchedCategories'])} categoria(s) de unsellableItems não correspondem a nenhuma categoria listada.")
        if no_status:
            warnings.append(f"{len(no_status)} item(ns) sem status na leitura do iFood: classificados como não verificados, nunca como disponíveis.")
        return info

    @staticmethod
    def _embedded_name(item: dict) -> str | None:
        products = item.get("products") or []
        return (item.get("name") or (item.get("product") or {}).get("name")
                or (products[0].get("name") if products and isinstance(products[0], dict) else None) or item.get("itemName"))

    def _normalize(self, mid: str, catalog: dict, categories: list[dict], unsellable: av.UnsellableIndex | None,
                   names: dict[str, str]) -> dict:
        """Uma só regra (`av.classify_item` / `av.classify_option`) decide a disponibilidade de cada item e adicional; os
        indicadores abaixo apenas contam o `availability` já decidido. Ausência em `unsellableItems` NÃO torna ninguém disponível."""
        contexts = av.catalog_contexts(catalog)
        primary = av.primary_context(contexts)
        items_out: list[dict] = []
        for category in categories:
            for item in _list_of(category, "items"):
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or item.get("itemId") or "")
                verdict = av.classify_item(item, category, contexts=contexts, unsellable=unsellable)
                groups = []
                for group in _list_of(item, "optionGroups"):
                    if not isinstance(group, dict):
                        continue
                    options = []
                    for opt in _options_of(group):
                        info = av.classify_option(opt, group, contexts=contexts)
                        options.append({"id": opt.get("id"), "productId": opt.get("productId"),
                                        "name": opt.get("name") or names.get(str(opt.get("productId"))),
                                        **{k: info[k] for k in ("status", "rootStatus", "statusSource", "groupStatus", "blockedBy",
                                                                "availability", "available", "contexts")},
                                        "price": _price(opt, primary)})
                    group_status = av.effective_status(group, primary)
                    unavailable_options = sum(1 for o in options if o["available"] is False)
                    groups.append({"id": group.get("id"), "name": group.get("name"), "status": group.get("status"),
                                   "available": av.is_available(group_status) if group_status else None,
                                   "min": group.get("min"), "max": group.get("max"), "options": options,
                                   "pausedOptions": unavailable_options, "unavailableOptions": unavailable_options,
                                   "unknownOptions": sum(1 for o in options if o["available"] is None)})
                product_id = item.get("productId") or ((item.get("products") or [{}])[0] or {}).get("id")
                items_out.append({
                    "id": item_id or None, "productId": product_id, "externalCode": item.get("externalCode"),
                    "name": self._embedded_name(item) or names.get(str(product_id)) or None,
                    "description": item.get("description"),
                    "categoryId": category.get("id"), "categoryName": category.get("name") or "Sem categoria",
                    "categoryStatus": category.get("status"), "statusFrom": item.get("statusFrom") or "listing",
                    "price": _price(item, primary), **verdict, "optionGroups": groups,
                    # Agenda de disponibilidade (`item.shifts`, só leitura aqui): None = o iFood não informou; [] = sem agenda.
                    "shifts": shifts_view(item.get("shifts")),
                })
        by_kind = {k: 0 for k in av.KINDS}
        for i in items_out:
            by_kind[i["availability"]] += 1
        unavailable = [i for i in items_out if i["availability"] != av.AVAILABLE]     # indisponíveis confirmados + não verificados
        options_all = [o for i in items_out for g in i["optionGroups"] for o in g["options"]]
        per_category: dict[Any, int] = {}
        for i in items_out:
            per_category[i["categoryId"]] = per_category.get(i["categoryId"], 0) + 1
        return {
            "merchantId": mid,
            "catalog": {"catalogId": catalog.get("catalogId"), "context": catalog.get("context") or catalog.get("catalogContext"),
                        "status": catalog.get("status"), "statusContext": primary},
            # Todas as categorias (inclusive as vazias): a tela de homologação precisa delas para criar itens e atualizar categorias.
            "categories": [{"id": c.get("id"), "name": c.get("name") or "Sem nome", "status": c.get("status"), "index": c.get("index"),
                            "externalCode": c.get("externalCode"), "items": per_category.get(c.get("id"), 0)} for c in categories],
            "summary": {"categories": len(categories), "items": len(items_out), "unavailableItems": len(unavailable),
                        "unknownItems": by_kind[av.UNKNOWN], "byAvailability": by_kind,
                        "pausedOptions": sum(1 for o in options_all if o["available"] is False),      # nome antigo de `unavailableOptions`
                        "unavailableOptions": sum(1 for o in options_all if o["available"] is False),
                        "unknownOptions": sum(1 for o in options_all if o["available"] is None),
                        "itemsWithChannelDivergence": sum(1 for i in items_out if i["partialContexts"]),
                        "itemsWithRootContextDivergence": sum(1 for i in items_out if i["rootDiffersFromContext"])},
            "items": items_out,
        }


def snapshot_rows(snapshot: dict, merchant_name: str) -> list[dict]:
    """Linhas no layout do portal (CSV_HEADERS) + motivo — para COMPARAR com a fonte atual (PostgreSQL) sem substituí-la."""
    rows = []
    for i in snapshot["items"]:
        rows.append({"lojasSimpleName": merchant_name, "categoriesName": i["categoryName"],
                     "rowsName": i["name"] or f"(produto {i['productId']})",
                     "status": ("Ativo" if i["availability"] == av.AVAILABLE
                                else "Indeterminado" if i["availability"] == av.UNKNOWN else "Pausado"),
                     "priceValue": "" if i["price"] is None else f"{i['price']:.2f}".replace(".", ","),
                     "motivo": i["availability"], "codigos": ";".join(r["code"] for r in i["reasons"])})
    return rows
