"""Escritas da HOMOLOGAÇÃO do Catalog (e critérios de escrita do Merchant) — só na loja de teste.

Travas aplicadas NO BACKEND, nesta ordem, antes de qualquer chamada ao iFood (a interface apenas reflete o estado):
  1. administrador autenticado (feito pela rota, antes de chegar aqui);
  2. estágio do deploy: NUNCA em produção; só `preview` ou `development` explícitos (estágio desconhecido = bloqueado);
  3. flag `IFOOD_WRITES_ENABLED` (desligada por padrão);
  4. `IFOOD_TEST_MERCHANT_ID` definido e igual à loja da requisição (UUID validado) — nenhuma outra loja aceita escrita;
  5. autorização explícita por operação: cabeçalho `X-Portal-Confirm-Write` com o ID da loja (a tela só o envia depois que o
     administrador confirma). Também força a pré-verificação CORS, o que barra requisições forjadas de outros sites.
Toda operação (inclusive as negadas) é auditada (`audit.py`). Nada aqui toca o banco de dados nem a fonte do dashboard.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .. import hosting
from . import catalog_model as model
from .api import ApiResult, IFoodApi
from .audit import AuditTrail
from .config import IFoodSettings
from .errors import IFoodError
from .service import IFoodReader

CATALOG = "/catalog/v2.0/merchants"
MERCHANT = "/merchant/v1.0/merchants"
VERIFY_BUDGET = 2.0                    # critério do iFood: preço/status refletidos em até 2 segundos
VERIFY_INTERVAL = 0.4
CONFIRM_HEADER = "X-Portal-Confirm-Write"
SCENARIOS = ("item_not_found", "missing_fields", "invalid_price", "invalid_json", "duplicate_external_code")


@dataclass(frozen=True)
class WriteContext:
    actor: str
    confirmation: str | None = None     # valor do cabeçalho X-Portal-Confirm-Write


def _json_bytes_invalid() -> bytes:
    return b'{"item": {"id": '            # JSON truncado de propósito (cenário "400 com JSON inválido")


class Homologation:
    def __init__(self, settings: IFoodSettings, api: IFoodApi, reader: IFoodReader, audit: AuditTrail, *,
                 stage: Callable[[], str] = hosting.deployment_stage,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.api = api
        self.reader = reader
        self.audit = audit
        self._stage = stage
        self._sleep = sleep
        self._clock = clock

    # ------------------------------------------------------------------ travas
    def guard_state(self, merchant_id: str | None = None) -> dict:
        """Estado de cada trava (para a tela explicar por que as escritas estão bloqueadas). Não executa nada."""
        s, stage = self.settings, self._stage()
        mid = (merchant_id or "").strip().lower()
        blockers: list[str] = []
        if stage == hosting.PRODUCTION:
            blockers.append("Ambiente de produção do portal: escritas no iFood são proibidas.")
        elif stage not in (hosting.PREVIEW, hosting.DEVELOPMENT):
            blockers.append("Ambiente não identificado (Vercel Preview ou APP_ENV=development): escritas bloqueadas.")
        if not s.writes_enabled:
            blockers.append("IFOOD_WRITES_ENABLED está desligada neste ambiente.")
        if not s.test_merchant_id:
            blockers.append("IFOOD_TEST_MERCHANT_ID não definido: não há loja de teste liberada para escrita.")
        elif mid and mid != s.test_merchant_id:
            blockers.append("A loja selecionada não é a loja de teste configurada.")
        return {"stage": stage or "unknown", "writesEnabled": s.writes_enabled, "testMerchantConfigured": bool(s.test_merchant_id),
                "testMerchantId": s.test_merchant_id or None, "merchantIsTest": (mid == s.test_merchant_id) if (mid and s.test_merchant_id) else None,
                "canWrite": not blockers, "blockers": blockers, "confirmHeader": CONFIRM_HEADER}

    def authorize(self, merchant_id: str, confirmation: str | None) -> str:
        stage = self._stage()
        if stage == hosting.PRODUCTION:
            raise IFoodError("not_allowed", "Escritas no iFood são proibidas no ambiente de produção do portal.")
        if stage not in (hosting.PREVIEW, hosting.DEVELOPMENT):
            raise IFoodError("not_allowed", "Ambiente não identificado: escritas bloqueadas (use o Preview da Vercel ou APP_ENV=development).")
        if not self.settings.writes_enabled:
            raise IFoodError("not_allowed", "Escritas no iFood estão desligadas neste ambiente (IFOOD_WRITES_ENABLED).")
        if not self.settings.test_merchant_id:
            raise IFoodError("not_allowed", "IFOOD_TEST_MERCHANT_ID não definido: escritas só são aceitas na loja de teste.")
        try:
            mid = IFoodApi.merchant_id(merchant_id)
        except IFoodError as error:
            raise IFoodError("validation", "ID de loja inválido.", fields={"merchantId": "Deve ser um UUID."}) from error
        if mid != self.settings.test_merchant_id:
            raise IFoodError("not_allowed", "Escritas só são permitidas na loja de teste configurada.")
        if str(confirmation or "").strip().lower() != mid:
            raise IFoodError("not_allowed", "Autorização explícita ausente: confirme a operação na tela (cabeçalho de confirmação).")
        return mid

    # ------------------------------------------------------------------ execução auditada
    def _seg(self, value: str) -> str:
        try:
            return IFoodApi.seg(value)
        except IFoodError as error:
            raise IFoodError("validation", "Identificador inválido.", fields={"id": "Use apenas letras, números, '-' e '_'."}) from error

    def _prepare(self, ctx: WriteContext, action: str, merchant_id: str, builder: Callable[[str], Any] | None = None) -> tuple[str, Any]:
        """Trava de autorização PRIMEIRO; só depois valida/monta o corpo. Negações e recusas locais também são auditadas."""
        stage = self._stage()
        try:
            mid = self.authorize(merchant_id, ctx.confirmation)
            return mid, (builder(mid) if builder else None)
        except IFoodError as error:
            self.audit.denied(actor=ctx.actor, stage=stage, action=action, merchant_id=str(merchant_id)[:40],
                              reason=f"{error.kind}: {error.message}")
            raise

    async def _send(self, ctx: WriteContext, mid: str, *, action: str, method: str, path: str, label: str, body: Any = None,
                    params: dict | None = None, raw_body: bytes | None = None, deliberate: bool = False,
                    request_summary: Any = None) -> tuple[ApiResult, dict]:
        record = self.audit.start(actor=ctx.actor, stage=self._stage(), action=action, merchant_id=mid, method=method, endpoint=label,
                                  request=request_summary if request_summary is not None else (body if raw_body is None else "<corpo bruto inválido de propósito>"),
                                  deliberate_invalid=deliberate)
        started = self._clock()
        try:
            result = await self.api.execute(method, path, label=label, params=params, json_body=body, raw_body=raw_body, write=True)
        except IFoodError as error:
            record.update(outcome="error", durationMs=int((self._clock() - started) * 1000), errorKind=error.kind,
                          upstreamStatus=error.upstream_status, upstreamCode=error.upstream_code, message=error.message)
            record["auditPersisted"] = await self.audit.finish(record)
            error.extra = {**(error.extra or {}), "operation": record}
            raise
        record.update(outcome="ok", durationMs=int((self._clock() - started) * 1000), upstreamStatus=result.status,
                      response=model_trim(result.payload))
        record["auditPersisted"] = await self.audit.finish(record)
        return result, record

    # ------------------------------------------------------------------ leituras de apoio (sem as travas de escrita)
    async def get_item(self, merchant_id: str, item_id: str) -> dict:
        mid = self.reader.ensure_allowed(merchant_id)
        return await self.api.get(f"{CATALOG}/{self._seg(mid)}/items/{self._seg(item_id)}/flat",
                                  label="/catalog/v2.0/merchants/{merchantId}/items/{itemId}/flat")

    async def batch_status(self, merchant_id: str, batch_id: str) -> dict:
        mid = self.reader.ensure_allowed(merchant_id)
        payload = await self.api.get(f"{CATALOG}/{self._seg(mid)}/batch/{self._seg(batch_id)}",
                                     label="/catalog/v2.0/merchants/{merchantId}/batch/{batchId}")
        return payload if isinstance(payload, dict) else {"raw": payload}

    async def interruptions(self, merchant_id: str) -> list:
        mid = self.reader.ensure_allowed(merchant_id)
        payload = await self.api.get(f"{MERCHANT}/{self._seg(mid)}/interruptions", label="/merchant/v1.0/merchants/{merchantId}/interruptions")
        return payload if isinstance(payload, list) else []

    async def opening_hours(self, merchant_id: str) -> Any:
        mid = self.reader.ensure_allowed(merchant_id)
        return await self.api.get(f"{MERCHANT}/{self._seg(mid)}/opening-hours", label="/merchant/v1.0/merchants/{merchantId}/opening-hours")

    async def _verify(self, mid: str, item_id: str, matches: Callable[[dict], bool]) -> dict:
        """Confere no iFood (GET flat) se a alteração apareceu, repetindo por até 2 s (critério de sincronização)."""
        started, attempts = self._clock(), 0
        while True:
            attempts += 1
            try:
                flat = await self.api.get(f"{CATALOG}/{self._seg(mid)}/items/{self._seg(item_id)}/flat",
                                          label="/catalog/v2.0/merchants/{merchantId}/items/{itemId}/flat")
            except IFoodError as error:
                return {"matched": None, "attempts": attempts, "elapsedMs": int((self._clock() - started) * 1000),
                        "error": error.kind, "withinBudget": False}
            if isinstance(flat, dict) and matches(flat):
                elapsed = self._clock() - started
                return {"matched": True, "attempts": attempts, "elapsedMs": int(elapsed * 1000), "withinBudget": elapsed <= VERIFY_BUDGET}
            if self._clock() - started + VERIFY_INTERVAL > VERIFY_BUDGET:
                return {"matched": False, "attempts": attempts, "elapsedMs": int((self._clock() - started) * 1000), "withinBudget": False}
            await self._sleep(VERIFY_INTERVAL)

    # ------------------------------------------------------------------ categorias
    async def create_category(self, ctx: WriteContext, merchant_id: str, catalog_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "category.create", merchant_id, lambda _m: model.category_create_body(data))
        result, op = await self._send(ctx, mid, action="category.create", method="POST",
                                      path=f"{CATALOG}/{mid}/catalogs/{self._seg(catalog_id)}/categories",
                                      label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories", body=body)
        return {"operation": op, "result": result.payload, "sent": body}

    async def update_category(self, ctx: WriteContext, merchant_id: str, catalog_id: str, category_id: str, data: Any) -> dict:
        def build(_m: str) -> dict:
            p = model.Problems()
            model.uuid_field(category_id, "categoryId", p)
            p.raise_if_any()
            return model.category_update_body(data)
        mid, body = self._prepare(ctx, "category.update", merchant_id, build)
        result, op = await self._send(ctx, mid, action="category.update", method="PATCH",
                                      path=f"{CATALOG}/{mid}/catalogs/{self._seg(catalog_id)}/categories/{self._seg(category_id)}",
                                      label="/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories/{categoryId}", body=body)
        return {"operation": op, "result": result.payload, "sent": body}

    # ------------------------------------------------------------------ itens
    async def upsert_item(self, ctx: WriteContext, merchant_id: str, data: Any, *, action: str = "item.upsert") -> dict:
        mid, (payload, ids) = self._prepare(ctx, action, merchant_id, lambda _m: model.item_payload(data))
        result, op = await self._send(ctx, mid, action=action, method="PUT", path=f"{CATALOG}/{mid}/items",
                                      label="/catalog/v2.0/merchants/{merchantId}/items", body=payload)
        verification = await self._verify(mid, ids["itemId"], lambda flat: not diff_item(payload, flat))
        if verification["matched"] is False:
            verification["differences"] = diff_item(payload, (await self._safe_flat(mid, ids["itemId"])) or {})
        return {"operation": op, "ids": ids, "sent": payload, "verification": verification}

    async def _safe_flat(self, mid: str, item_id: str) -> dict | None:
        try:
            return await self.api.get(f"{CATALOG}/{self._seg(mid)}/items/{self._seg(item_id)}/flat",
                                      label="/catalog/v2.0/merchants/{merchantId}/items/{itemId}/flat")
        except IFoodError:
            return None

    async def upsert_languages(self, ctx: WriteContext, merchant_id: str, data: Any) -> dict:
        mid, built = self._prepare(ctx, "item.languages", merchant_id, lambda _m: model.language_items(data))   # valida TUDO antes do 1º idioma
        results = []
        for payload, ids, locale in built:
            result, op = await self._send(ctx, mid, action=f"item.language.{locale}", method="PUT", path=f"{CATALOG}/{mid}/items",
                                          label="/catalog/v2.0/merchants/{merchantId}/items", body=payload)
            verification = await self._verify(mid, ids["itemId"], lambda flat, payload=payload: not diff_item(payload, flat))
            results.append({"locale": locale, "operation": op, "ids": ids, "sent": payload, "verification": verification})
        return {"languages": results}

    async def set_item_price(self, ctx: WriteContext, merchant_id: str, item_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "item.price", merchant_id, lambda _m: model.item_price_body(item_id, data))
        result, op = await self._send(ctx, mid, action="item.price", method="PATCH", path=f"{CATALOG}/{mid}/items/price",
                                      label="/catalog/v2.0/merchants/{merchantId}/items/price", body=body)

        def matches(flat: dict) -> bool:
            item = flat.get("item") or {}
            if "price" in body and _value(item.get("price")) != body["price"]["value"]:
                return False
            return all(_context_value(item, c["catalogContext"], "price") == c["value"] for c in body["priceByCatalog"])
        return {"operation": op, "sent": body, "verification": await self._verify(mid, item_id, matches)}

    async def set_item_status(self, ctx: WriteContext, merchant_id: str, item_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "item.status", merchant_id, lambda _m: model.item_status_body(item_id, data))
        result, op = await self._send(ctx, mid, action="item.status", method="PATCH", path=f"{CATALOG}/{mid}/items/status",
                                      label="/catalog/v2.0/merchants/{merchantId}/items/status", body=body)

        def matches(flat: dict) -> bool:
            item = flat.get("item") or {}
            if "status" in body and str(item.get("status", "")).upper() != body["status"]:
                return False
            return all(str(_context_value(item, c["catalogContext"], "status") or "").upper() == c["status"] for c in body["statusByCatalog"])
        return {"operation": op, "sent": body, "verification": await self._verify(mid, item_id, matches)}

    async def set_option_price(self, ctx: WriteContext, merchant_id: str, option_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "option.price", merchant_id, lambda _m: model.option_price_body(option_id, data))
        result, op = await self._send(ctx, mid, action="option.price", method="PATCH", path=f"{CATALOG}/{mid}/options/price",
                                      label="/catalog/v2.0/merchants/{merchantId}/options/price", body=body)
        return {"operation": op, "sent": body, "result": result.payload}

    async def set_option_status(self, ctx: WriteContext, merchant_id: str, option_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "option.status", merchant_id, lambda _m: model.option_status_body(option_id, data))
        result, op = await self._send(ctx, mid, action="option.status", method="PATCH", path=f"{CATALOG}/{mid}/options/status",
                                      label="/catalog/v2.0/merchants/{merchantId}/options/status", body=body)
        return {"operation": op, "sent": body, "result": result.payload}

    async def batch_update(self, ctx: WriteContext, merchant_id: str, kind: str, data: Any) -> dict:
        if kind not in ("price", "status"):
            raise IFoodError("validation", "Tipo de lote inválido.", fields={"kind": "Use price ou status."})
        mid, (entries, params) = self._prepare(ctx, f"batch.{kind}", merchant_id, lambda _m: model.batch_body(data, kind=kind))
        result, op = await self._send(ctx, mid, action=f"batch.{kind}", method="PATCH", path=f"{CATALOG}/{mid}/products/{kind}",
                                      label=f"/catalog/v2.0/merchants/{{merchantId}}/products/{kind}", body=entries, params=params or None,
                                      request_summary={"entries": len(entries), "params": params, "sample": entries[:3]})
        payload = result.payload if isinstance(result.payload, dict) else {}
        return {"operation": op, "batchId": payload.get("batchId"), "url": payload.get("url"), "entries": len(entries)}

    # ------------------------------------------------------------------ Merchant
    async def create_interruption(self, ctx: WriteContext, merchant_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "interruption.create", merchant_id, lambda _m: model.interruption_body(data))
        result, op = await self._send(ctx, mid, action="interruption.create", method="POST", path=f"{MERCHANT}/{mid}/interruptions",
                                      label="/merchant/v1.0/merchants/{merchantId}/interruptions", body=body)
        return {"operation": op, "result": result.payload, "sent": body}

    async def delete_interruption(self, ctx: WriteContext, merchant_id: str, interruption_id: str) -> dict:
        mid, _ = self._prepare(ctx, "interruption.delete", merchant_id, lambda _m: self._seg(interruption_id))
        result, op = await self._send(ctx, mid, action="interruption.delete", method="DELETE",
                                      path=f"{MERCHANT}/{mid}/interruptions/{self._seg(interruption_id)}",
                                      label="/merchant/v1.0/merchants/{merchantId}/interruptions/{interruptionId}",
                                      request_summary={"interruptionId": interruption_id})
        return {"operation": op}

    async def put_opening_hours(self, ctx: WriteContext, merchant_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "opening-hours.put", merchant_id, lambda m: model.opening_hours_body(m, data))
        result, op = await self._send(ctx, mid, action="opening-hours.put", method="PUT", path=f"{MERCHANT}/{mid}/opening-hours",
                                      label="/merchant/v1.0/merchants/{merchantId}/opening-hours", body=body)
        return {"operation": op, "result": result.payload, "sent": body}

    # ------------------------------------------------------------------ cenários de erro (testes controlados do checklist)
    async def run_scenario(self, ctx: WriteContext, merchant_id: str, name: str, data: Any) -> dict:
        """Provoca, na loja de teste, os erros que o checklist de homologação pede para demonstrar. O iFood responder com
        erro é o resultado ESPERADO: ele volta como `handled` (código, mensagem e status) com HTTP 200 do portal."""
        d = data if isinstance(data, dict) else {}

        def build(mid: str) -> dict:
            if name not in SCENARIOS:
                raise IFoodError("validation", "Cenário desconhecido.", fields={"scenario": f"Use um de: {', '.join(SCENARIOS)}."})
            base: dict[str, Any] = {"method": "PUT", "path": f"{CATALOG}/{mid}/items", "label": "/catalog/v2.0/merchants/{merchantId}/items",
                                    "expected": "400 (VALIDATION_ERROR)"}
            if name == "item_not_found":
                base.update(method="PATCH", path=f"{CATALOG}/{mid}/items/status", label="/catalog/v2.0/merchants/{merchantId}/items/status",
                            body={"itemId": model.new_id(), "status": "UNAVAILABLE", "statusByCatalog": []}, expected="404 (NOT_FOUND)")
            elif name == "missing_fields":
                base.update(body={"item": {"id": model.new_id(), "type": "DEFAULT", "status": "AVAILABLE"}, "products": [],
                                  "optionGroups": [], "options": []}, deliberate=True)
            elif name == "invalid_price":
                payload, _ = model.item_payload({"categoryId": d.get("categoryId"), "name": "Cenário preço inválido", "price": 1})
                payload["item"]["price"] = {"value": -1}
                base.update(body=payload, deliberate=True)
            elif name == "invalid_json":
                base.update(raw_body=_json_bytes_invalid(), deliberate=True)
            else:                                               # duplicate_external_code
                payload, _ = model.item_payload({"categoryId": d.get("categoryId"), "name": "Cenário código duplicado", "price": 1,
                                                 "externalCode": d.get("externalCode") or ""})
                if not d.get("externalCode"):
                    raise IFoodError("validation", "Informe o código externo de um item existente.",
                                     fields={"externalCode": "Obrigatório neste cenário."})
                base.update(body=payload, expected="409 (CONFLICT) — ou o iFood reaproveita o item, como diz a documentação")
            return base

        mid, plan = self._prepare(ctx, f"scenario.{name}", merchant_id, build)
        expected = plan.pop("expected")
        try:
            result, op = await self._send(ctx, mid, action=f"scenario.{name}", **plan)
        except IFoodError as error:
            operation = (error.extra or {}).get("operation")
            if not operation:
                raise
            return {"scenario": name, "expected": expected, "operation": operation,
                    "handled": {"kind": error.kind, "httpStatus": error.upstream_status, "upstreamCode": error.upstream_code,
                                "message": error.message}}
        return {"scenario": name, "expected": expected, "operation": op,
                "handled": {"kind": "accepted", "httpStatus": result.status, "upstreamCode": None,
                            "message": "O iFood aceitou a requisição (nenhum erro devolvido)."}}


# ------------------------------------------------------------------ comparação do que foi enviado com o que o iFood guardou
def _value(price: Any) -> float | None:
    if isinstance(price, dict) and price.get("value") is not None:
        try:
            return round(float(price["value"]), 2)
        except (TypeError, ValueError):
            return None
    return None


def _context_value(item: dict, context: str, field: str) -> Any:
    for modifier in item.get("contextModifiers") or []:
        if isinstance(modifier, dict) and modifier.get("catalogContext") == context:
            return _value(modifier.get("price")) if field == "price" else modifier.get(field)
    return None


def diff_item(sent: dict, flat: dict) -> list[str]:
    """Campos enviados que NÃO aparecem iguais no que o iFood devolve (`[]` = tudo sincronizado)."""
    if not isinstance(flat, dict) or not isinstance(flat.get("item"), dict):
        return ["item"]
    out: list[str] = []
    item, sent_item = flat["item"], sent["item"]
    products = {str(p.get("id")): p for p in flat.get("products") or [] if isinstance(p, dict)}
    product = products.get(sent_item["productId"]) or {}
    sent_product = next(p for p in sent["products"] if p["id"] == sent_item["productId"])
    checks = [("name", sent_product.get("name"), product.get("name")),
              ("description", sent_product.get("description"), product.get("description")),
              ("price", sent_item["price"]["value"], _value(item.get("price"))),
              ("status", sent_item["status"], str(item.get("status", "")).upper()),
              ("externalCode", sent_item["externalCode"], item.get("externalCode")),
              ("categoryId", sent_item["categoryId"], item.get("categoryId"))]
    for field, expected, found in checks:
        if expected is not None and expected != found:
            out.append(field)
    for modifier in sent_item.get("contextModifiers", []):
        ctx = modifier["catalogContext"]
        if "price" in modifier and _context_value(item, ctx, "price") != modifier["price"]["value"]:
            out.append(f"contextModifiers.{ctx}.price")
        if str(_context_value(item, ctx, "status") or "").upper() != modifier["status"]:
            out.append(f"contextModifiers.{ctx}.status")
    groups = {str(g.get("id")): g for g in flat.get("optionGroups") or [] if isinstance(g, dict)}
    options = {str(o.get("id")): o for o in flat.get("options") or [] if isinstance(o, dict)}
    for sent_group in sent["optionGroups"]:
        group = groups.get(sent_group["id"])
        if not group:
            out.append(f"optionGroups.{sent_group['name']}")
            continue
        if (group.get("min"), group.get("max")) != (sent_group["min"], sent_group["max"]):
            out.append(f"optionGroups.{sent_group['name']}.min/max")
        for option_id in sent_group["optionIds"]:
            sent_option = next(o for o in sent["options"] if o["id"] == option_id)
            found = options.get(option_id)
            if not found or _value(found.get("price")) != sent_option["price"]["value"]:
                out.append(f"options.{option_id[:8]}.price")
    return out


def model_trim(value: Any) -> Any:
    from .audit import _trim
    return _trim(value)
