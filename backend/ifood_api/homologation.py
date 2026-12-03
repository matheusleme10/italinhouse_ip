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
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .. import hosting
from . import availability_ops as ops
from . import catalog_model as model
from . import propagation as prop
from . import schedule_ops as sched
from .api import ApiResult, IFoodApi
from .audit import AuditTrail
from .concurrency import ENTITY_LOCKS, entity_key
from .config import IFoodSettings
from .errors import IFoodError
from .service import IFoodReader

CATALOG = "/catalog/v2.0/merchants"
MERCHANT = "/merchant/v1.0/merchants"
VERIFY_BUDGET = 2.0                    # critério do iFood: preço/status refletidos em até 2 segundos (NÃO é ampliado em nenhum caso)
VERIFY_INTERVAL = 0.4
_HINT = re.compile(r"[A-Za-z0-9_-]{1,64}")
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
            self.reader.invalidate(mid)                     # a escrita pode ter sido aplicada mesmo com erro/timeout: não reutiliza a leitura anterior
            record.update(outcome="error", durationMs=int((self._clock() - started) * 1000), errorKind=error.kind,
                          upstreamStatus=error.upstream_status, upstreamCode=error.upstream_code, message=error.message)
            record["auditPersisted"] = await self.audit.finish(record)
            error.extra = {**(error.extra or {}), "operation": record}
            raise
        self.reader.invalidate(mid)                         # o catálogo mudou: o próximo snapshot sempre vai ao iFood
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

    @staticmethod
    def _hints(data: Any) -> dict:
        """Dicas opcionais da tela (`verify: {catalogId, itemId}`) usadas só para CONFERIR; nunca vão para o iFood."""
        raw = data.get("verify") if isinstance(data, dict) else None
        raw = raw if isinstance(raw, dict) else {}

        def clean(value: Any) -> str | None:
            text = str(value or "").strip()
            return text if _HINT.fullmatch(text) else None
        item_id = clean(raw.get("itemId"))
        return {"catalogId": clean(raw.get("catalogId")), "itemId": item_id if item_id and model.is_uuid4(item_id) else None}

    async def _catalog_scope(self, mid: str, catalog_id: str | None, requested: list[str]) -> dict:
        """Contextos que o catálogo realmente tem. Leitura feita ANTES do PATCH, para não entrar no tempo de propagação."""
        if not requested:
            return {"known": None, "contexts": [], "catalogId": catalog_id}
        try:
            catalogs = await self.reader.list_catalogs(mid)
        except IFoodError as error:
            return {"known": False, "contexts": [], "catalogId": catalog_id, "reason": error.kind}
        return prop.catalog_contexts(catalogs, catalog_id)

    @staticmethod
    def _accepted(op: dict) -> dict:
        """Parte 1 da conferência: o iFood ACEITOU a requisição? (não diz nada sobre ela já estar refletida)."""
        return {"ok": op.get("outcome") == "ok", "httpStatus": op.get("upstreamStatus"), "durationMs": op.get("durationMs")}

    @staticmethod
    def _entity_check(pick: Callable[[dict], Any], expected: list[dict], applicable: set[str] | None, *, label: str) -> Callable[[dict], dict]:
        def check(flat: dict) -> dict:
            entity = pick(flat)
            if not isinstance(entity, dict):
                return {"ok": False, "observed": None, "checks": [{"scope": label, "field": "presence", "expected": "present", "observed": "absent", "ok": False}]}
            result = prop.evaluate(entity, expected, applicable)
            notes = prop.notes_for_root_change(entity, expected, applicable) if result["ok"] else []
            return {**result, "observed": prop.observe(entity), "notes": notes}
        return check

    async def _verify(self, mid: str, item_id: str, check: Callable[[dict], dict], *, accepted: dict | None = None,
                      scope: dict | None = None, requested: list[str] | None = None) -> dict:
        """Confere no iFood (GET items/{id}/flat) se a alteração apareceu, com o limite de homologação de 2 s (NÃO ampliado).

        Mantém separados: (1) requisição aceita (`accepted`), (2) alteração confirmada por leitura posterior (`confirmed`),
        (3) tempo de propagação (`propagationMs`, do fim do PATCH até a leitura que confirmou), (4) dentro/fora do limite
        (`verdict`, `withinLimit`) e (5) contextos efetivamente aplicáveis ao catálogo (`contexts`). Cada leitura fica em
        `attemptsLog` (só campos de preço/status; sem cabeçalhos nem credenciais).

        Se a janela de 2 s termina sem confirmação, faz UMA leitura de diagnóstico fora da janela (`afterWindow`) só para
        distinguir "propagou devagar" de "o valor não bate": ela nunca transforma o resultado em "dentro do limite"."""
        path = f"{CATALOG}/{self._seg(mid)}/items/{self._seg(item_id)}/flat"
        label = "/catalog/v2.0/merchants/{merchantId}/items/{itemId}/flat"
        started = self._clock()
        log: list[dict] = []
        limit_ms = int(VERIFY_BUDGET * 1000)

        def since(moment: float) -> int:
            return round((self._clock() - moment) * 1000)

        async def read(after_window: bool) -> tuple[dict | None, str | None]:
            began = self._clock()
            entry: dict[str, Any] = {"attempt": len(log) + 1, "startMs": round((began - started) * 1000), "afterWindow": after_window}
            try:
                flat = await self.api.get(path, label=label)
            except IFoodError as error:
                entry.update(atMs=since(started), readMs=since(began), ok=False, error=error.kind, httpStatus=error.upstream_status)
                log.append(entry)
                return None, error.kind
            outcome = check(flat) if isinstance(flat, dict) else {"ok": False, "checks": [], "observed": None}
            entry.update(atMs=since(started), readMs=since(began), ok=True, matched=outcome["ok"], observed=outcome.get("observed"), checks=outcome["checks"])
            log.append(entry)
            return outcome, None

        applicable = set(scope["contexts"]) if scope and scope.get("known") else None
        asked = list(requested or [])
        contexts = {"requested": asked, "catalogKnown": (scope or {}).get("known"), "catalogContexts": (scope or {}).get("contexts", []),
                    "catalogId": (scope or {}).get("catalogId"), "reason": (scope or {}).get("reason"),
                    "checked": [c for c in asked if applicable is None or c in applicable],
                    "notApplicable": [c for c in asked if applicable is not None and c not in applicable]}
        base = {"accepted": accepted, "limitMs": limit_ms, "contexts": contexts}

        final: dict | None = None
        while True:
            final, failure = await read(False)
            if failure:
                return {**base, "confirmed": None, "matched": None, "verdict": "unreadable", "error": failure, "withinLimit": False, "withinBudget": False,
                        "propagationMs": None, "windowMs": since(started), "elapsedMs": since(started), "attempts": len(log), "readings": len(log),
                        "lateRead": False, "checks": [], "differences": [], "notes": [], "attemptsLog": log}
            if final["ok"] is not False or round(self._clock() - started, 6) + VERIFY_INTERVAL > VERIFY_BUDGET + 1e-6:
                break
            await self._sleep(VERIFY_INTERVAL)
        in_window = len(log)
        late = False
        if final["ok"] is False:
            await self._sleep(VERIFY_INTERVAL)                                  # leitura de diagnóstico, já fora da janela
            late_outcome, _ = await read(True)
            late = True
            if late_outcome is not None:
                final = late_outcome
        last = log[-1]
        if final["ok"] is True:
            within = last["atMs"] <= limit_ms
            verdict, confirmed = ("confirmed_within_limit" if within else "confirmed_over_limit"), True
        elif final["ok"] is None:
            within, verdict, confirmed = False, "not_verifiable", None
        else:
            within, verdict, confirmed = False, "not_confirmed", False
        failing = final.get("differences") or [f"{c['scope']}.{c['field']}" for c in final["checks"] if c.get("ok") is False]
        return {**base, "confirmed": confirmed, "matched": confirmed, "verdict": verdict, "withinLimit": within, "withinBudget": within,
                "propagationMs": last["atMs"] if confirmed else None, "windowMs": log[in_window - 1]["atMs"], "elapsedMs": since(started),
                "attempts": in_window, "readings": len(log), "lateRead": late, "checks": final["checks"],
                "differences": [] if confirmed else failing, "notes": final.get("notes") or [], "attemptsLog": log}

    async def _finish_verification(self, op: dict, verification: dict) -> dict:
        verification["auditPersisted"] = await self.audit.add_verification(op, verification)
        return verification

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
        requested = [m["catalogContext"] for m in payload["item"].get("contextModifiers", [])]
        scope = await self._catalog_scope(mid, self._hints(data)["catalogId"], requested)
        result, op = await self._send(ctx, mid, action=action, method="PUT", path=f"{CATALOG}/{mid}/items",
                                      label="/catalog/v2.0/merchants/{merchantId}/items", body=payload)
        verification = await self._verify(mid, ids["itemId"], self._item_check(payload, scope), accepted=self._accepted(op), scope=scope, requested=requested)
        return {"operation": op, "ids": ids, "sent": payload, "verification": await self._finish_verification(op, verification)}

    @staticmethod
    def _item_check(payload: dict, scope: dict | None) -> Callable[[dict], dict]:
        applicable = set(scope["contexts"]) if scope and scope.get("known") else None

        def check(flat: dict) -> dict:
            differences = diff_item(payload, flat, applicable)
            return {"ok": not differences, "differences": differences, "observed": prop.observe(flat.get("item")),
                    "checks": [{"scope": "item", "field": name, "ok": False} for name in differences]}
        return check

    async def upsert_languages(self, ctx: WriteContext, merchant_id: str, data: Any) -> dict:
        mid, built = self._prepare(ctx, "item.languages", merchant_id, lambda _m: model.language_items(data))   # valida TUDO antes do 1º idioma
        results = []
        for payload, ids, locale in built:
            result, op = await self._send(ctx, mid, action=f"item.language.{locale}", method="PUT", path=f"{CATALOG}/{mid}/items",
                                          label="/catalog/v2.0/merchants/{merchantId}/items", body=payload)
            verification = await self._verify(mid, ids["itemId"], self._item_check(payload, None), accepted=self._accepted(op))
            results.append({"locale": locale, "operation": op, "ids": ids, "sent": payload, "verification": await self._finish_verification(op, verification)})
        return {"languages": results}

    # As escritas de preço/status de UMA entidade passam pela mesma fila (concurrency.py): duas operações simultâneas no mesmo item
    # não se sobrepõem nem confundem a conferência por leitura posterior uma da outra.
    async def set_item_price(self, ctx: WriteContext, merchant_id: str, item_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "item.price", merchant_id, lambda _m: model.item_price_body(item_id, data))
        async with ENTITY_LOCKS.hold(entity_key(mid, item_id)):
            return await self._patch_and_verify(ctx, mid, "item.price", "items/price", body, field="price", item_id=item_id,
                                                pick=lambda flat: flat.get("item"), hints=self._hints(data), by_context="priceByCatalog")

    async def set_item_status(self, ctx: WriteContext, merchant_id: str, item_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "item.status", merchant_id, lambda _m: model.item_status_body(item_id, data))
        async with ENTITY_LOCKS.hold(entity_key(mid, item_id)):
            return await self._patch_and_verify(ctx, mid, "item.status", "items/status", body, field="status", item_id=item_id,
                                                pick=lambda flat: flat.get("item"), hints=self._hints(data), by_context="statusByCatalog")

    async def set_option_price(self, ctx: WriteContext, merchant_id: str, option_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "option.price", merchant_id, lambda _m: model.option_price_body(option_id, data))
        hints = self._hints(data)
        async with ENTITY_LOCKS.hold(entity_key(mid, hints["itemId"], option_id)):
            return await self._patch_and_verify(ctx, mid, "option.price", "options/price", body, field="price", item_id=hints["itemId"],
                                                pick=lambda flat: self._find_option(flat, option_id), hints=hints, by_context="priceByCatalog")

    async def set_option_status(self, ctx: WriteContext, merchant_id: str, option_id: str, data: Any) -> dict:
        mid, body = self._prepare(ctx, "option.status", merchant_id, lambda _m: model.option_status_body(option_id, data))
        hints = self._hints(data)
        async with ENTITY_LOCKS.hold(entity_key(mid, hints["itemId"], option_id)):
            return await self._patch_and_verify(ctx, mid, "option.status", "options/status", body, field="status", item_id=hints["itemId"],
                                                pick=lambda flat: self._find_option(flat, option_id), hints=hints, by_context="statusByCatalog")

    @staticmethod
    def _find_option(flat: dict, option_id: str) -> dict | None:
        return next((o for o in flat.get("options") or [] if isinstance(o, dict) and str(o.get("id")).lower() == str(option_id).lower()), None)

    async def change_availability(self, ctx: WriteContext, merchant_id: str, kind: str, entity_id: str, data: Any) -> dict:
        """Pausar/reativar com um clique (item ou adicional), por canal, SEM o usuário informar UUID nem montar payload.

        Mesmas travas, auditoria e conferência de 2 s da homologação. O corpo do PATCH é montado a partir do estado REAL do item
        (`availability_ops.plan`): reativar também reativa o modificador do canal que segue UNAVAILABLE. Depois o catálogo é relido
        e o desfecho só é "confirmed" quando o item está de fato no estado pedido; restrições que continuam (categoria pausada,
        `unsellableItems`, grupo de complementos) saem em `remaining`. O HTTP 200 do PATCH nunca basta."""
        action_name = f"{kind}.availability" if kind in ("item", "option") else "availability"
        mid, req = self._prepare(ctx, action_name, merchant_id, lambda _m: model.availability_request(kind, entity_id, data))
        owner = req["id"] if kind == "item" else req["itemId"]
        # Travas e validação já passaram (negações são auditadas sem esperar). Duas operações no MESMO item entram em fila: a segunda
        # relê o estado depois da primeira e, se o item já está como pedido, não envia nada (`unchanged`).
        async with ENTITY_LOCKS.hold(entity_key(mid, owner)) as queued:
            result = await self._change_availability(ctx, mid, kind, req, owner, action_name)
        result["technical"]["queued"] = queued
        return result

    async def _change_availability(self, ctx: WriteContext, mid: str, kind: str, req: dict, owner: str, action_name: str) -> dict:
        # Leituras (não são escritas): canais do catálogo e o estado real do item/adicional, ANTES do PATCH.
        try:
            found = prop.catalog_contexts(await self.reader.list_catalogs(mid), req["catalogId"])
        except IFoodError:
            found = {"known": False, "contexts": []}
        contexts = found["contexts"] if found["known"] else None
        flat = await self.get_item(mid, owner)
        entity = (flat.get("item") if kind == "item" else self._find_option(flat, req["id"])) if isinstance(flat, dict) else None
        if not isinstance(entity, dict):
            raise IFoodError("not_found", "O item não foi encontrado no iFood." if kind == "item" else "O adicional não foi encontrado neste item.")
        if req["scope"] != ops.ALL and contexts and req["scope"] not in contexts:
            raise IFoodError("validation", f"O catálogo não tem o canal {req['scope']} (canais: {', '.join(contexts)}).",
                             fields={"scope": f"Canais do catálogo: {', '.join(contexts)}."})
        plan = ops.plan(entity, action=req["action"], scope=req["scope"], contexts=contexts)

        wrote, operation, verification, sent = False, None, None, None
        if not plan["noop"]:
            builder = model.item_status_body if kind == "item" else model.option_status_body
            body = builder(req["id"], ops.request_data(plan))
            endpoint = "items/status" if kind == "item" else "options/status"
            picker = (lambda flat_: flat_.get("item")) if kind == "item" else (lambda flat_: self._find_option(flat_, req["id"]))
            out = await self._patch_and_verify(ctx, mid, action_name, endpoint, body, field="status", item_id=owner, pick=picker,
                                               hints={"catalogId": req["catalogId"], "itemId": owner}, by_context="statusByCatalog")
            wrote, operation, verification, sent = True, out["operation"], out["verification"], out["sent"]

        # Releitura do catálogo (a escrita já invalidou o cache): é ela que diz se o item voltou a aparecer como disponível.
        settled, found_entry, problem, name = None, None, None, None
        try:
            snapshot = await self.reader.catalog_snapshot(mid, catalog_id=req["catalogId"], refresh=True)
            found_entry = ops.find_in_snapshot(snapshot, kind, req["id"], owner)
            primary = (snapshot.get("catalog") or {}).get("statusContext") or "DEFAULT"
            if found_entry is None:
                problem = "listing"
            elif kind == "item":
                settled, name = ops.settle_item(found_entry, plan, primary=primary), found_entry.get("name")
            else:
                settled, name = ops.settle_option(found_entry, plan, primary=primary), found_entry.get("name")
        except IFoodError:
            problem = "listing"
        if wrote and (verification or {}).get("confirmed") is None:
            problem = "verification"

        outcome = ops.decide(wrote=wrote, verification=verification, settled=settled)
        propagation = ops.propagation_summary(verification)
        remaining = settled["remaining"] if settled else []
        return {
            "kind": kind, "id": req["id"], "itemId": owner, "name": name, "action": req["action"], "scope": plan["scope"],
            "scopeContexts": plan["scopeContexts"], "outcome": outcome, "ok": outcome in ops.SUCCESS,
            "tone": ops.tone_for(outcome, propagation), "wrote": wrote,
            "message": ops.message_for(outcome, kind=kind, name=name, plan_=plan, remaining=remaining, propagation=propagation, problem=problem),
            "before": {"rootStatus": plan["before"]["root"], "contexts": {c: v["status"] for c, v in plan["before"]["contexts"].items()}},
            "after": settled["view"] if settled else None, "remaining": remaining, "propagation": propagation,
            # Detalhes técnicos (UUIDs, corpo enviado, tentativas de leitura): a tela os recolhe e só os administradores os veem.
            "technical": {"plan": {k: plan[k] for k in ("target", "scope", "scopeContexts", "root", "byContext", "noop")},
                          "sent": sent, "operation": operation, "verification": verification,
                          "contextsKnown": found["known"], "catalogContexts": contexts},
        }

    async def _patch_and_verify(self, ctx: WriteContext, mid: str, action: str, endpoint: str, body: dict, *, field: str, item_id: str | None,
                                pick: Callable[[dict], Any], hints: dict, by_context: str) -> dict:
        """PATCH de preço/status (item ou adicional) + conferência por leitura posterior do item (`GET items/{id}/flat`).

        `item_id` é o item lido para conferir; adicional sem item informado é enviado normalmente, mas fica `not_verified`."""
        requested = [str(entry["catalogContext"]) for entry in body.get(by_context) or []]
        scope = await self._catalog_scope(mid, hints["catalogId"], requested)             # leitura, antes do PATCH
        result, op = await self._send(ctx, mid, action=action, method="PATCH", path=f"{CATALOG}/{mid}/{endpoint}",
                                      label=f"/catalog/v2.0/merchants/{{merchantId}}/{endpoint}", body=body)
        out: dict[str, Any] = {"operation": op, "sent": body}
        if not item_id:
            out["verification"] = {"accepted": self._accepted(op), "verdict": "not_verified", "confirmed": None, "matched": None,
                                   "reason": "item_not_informed", "withinLimit": False, "withinBudget": False, "limitMs": int(VERIFY_BUDGET * 1000),
                                   "contexts": {"requested": requested}, "attemptsLog": []}
            return out
        applicable = set(scope["contexts"]) if scope.get("known") else None
        label = "option" if action.startswith("option") else "item"
        check = self._entity_check(pick, prop.expectations(body, field), applicable, label=label)
        verification = await self._verify(mid, item_id, check, accepted=self._accepted(op), scope=scope, requested=requested)
        out["verification"] = await self._finish_verification(op, verification)
        return out

    # ------------------------------------------------------------------ agenda de disponibilidade do item (`item.shifts`)
    @staticmethod
    def _item_name(flat: dict) -> str | None:
        item = flat.get("item") if isinstance(flat.get("item"), dict) else {}
        for product in flat.get("products") or []:
            if isinstance(product, dict) and str(product.get("id")) == str(item.get("productId")) and product.get("name"):
                return str(product["name"])
        return None

    async def set_item_schedule(self, ctx: WriteContext, merchant_id: str, item_id: str, data: Any) -> dict:
        """Agenda de disponibilidade do produto (turnos por dia da semana) — `PATCH /items/{itemId}` com SOMENTE `shifts`.

        O endpoint é JSON Merge Patch: só os campos enviados mudam. Por isso o corpo nunca leva preço, status, adicionais ou
        qualquer outro campo (nem `PUT /items`, que substituiria o item inteiro). Mesmas travas, auditoria e janela de 2 s; o
        item é lido ANTES (para não enviar o que já está igual) e DEPOIS (a agenda tem de aparecer, e os demais campos têm de
        continuar iguais). Mesma fila por item que pausar/reativar: duas operações no mesmo produto nunca se cruzam."""
        mid, body = self._prepare(ctx, "item.schedule", merchant_id, lambda _m: model.item_schedule_body(item_id, data))
        async with ENTITY_LOCKS.hold(entity_key(mid, item_id)) as queued:
            result = await self._change_schedule(ctx, mid, str(item_id).lower(), body)
        result["technical"]["queued"] = queued
        return result

    async def _change_schedule(self, ctx: WriteContext, mid: str, item_id: str, body: dict) -> dict:
        flat = await self.get_item(mid, item_id)                                       # leitura, antes de qualquer envio
        item = flat.get("item") if isinstance(flat, dict) else None
        if not isinstance(item, dict):
            raise IFoodError("not_found", "O item não foi encontrado no iFood.")
        name = self._item_name(flat)
        wanted = model.shifts_view(body["shifts"]) or []
        before = model.shifts_view(item.get("shifts"))
        baseline = model.schedule_integrity(flat)
        seen: dict[str, Any] = {"flat": flat}

        wrote, operation, verification, sent = False, None, None, None
        if before is None or before != wanted:
            def check(read: Any) -> dict:
                seen["flat"] = read
                entity = read.get("item") if isinstance(read, dict) else None
                found = model.shifts_view(entity.get("shifts")) if isinstance(entity, dict) else None
                ok = found == wanted
                return {"ok": ok, "observed": {"shifts": found}, "notes": [],
                        "checks": [{"scope": "item", "field": "shifts", "expected": wanted, "observed": found, "ok": ok}]}

            _result, operation = await self._send(ctx, mid, action="item.schedule", method="PATCH",
                                                  path=f"{CATALOG}/{mid}/items/{self._seg(item_id)}",
                                                  label="/catalog/v2.0/merchants/{merchantId}/items/{itemId}", body=body)
            wrote, sent = True, body
            verification = await self._verify(mid, item_id, check, accepted=self._accepted(operation), requested=[])

        changed = model.schedule_integrity_diff(baseline, model.schedule_integrity(seen["flat"]))
        if verification is not None:
            verification["integrity"] = {"ok": not changed, "changed": changed, "fieldsCompared": list(baseline)}
            verification = await self._finish_verification(operation, verification)
        outcome = sched.decide(wrote=wrote, verification=verification, changed=changed)
        propagation = ops.propagation_summary(verification)
        final = model.shifts_view((seen["flat"].get("item") or {}).get("shifts")) if isinstance(seen["flat"], dict) else None
        return {
            "kind": "schedule", "id": item_id, "itemId": item_id, "name": name, "action": "schedule", "outcome": outcome,
            "ok": outcome in sched.SUCCESS, "tone": sched.tone_for(outcome, propagation), "wrote": wrote,
            "message": sched.message_for(outcome, name=name, wanted=wanted, changed=changed, propagation=propagation),
            "before": {"shifts": before}, "after": {"shifts": final}, "requested": {"shifts": wanted},
            "integrity": {"ok": not changed, "changed": changed}, "propagation": propagation,
            "technical": {"sent": sent, "operation": operation, "verification": verification, "plan": {"noop": not wrote}},
        }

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


def diff_item(sent: dict, flat: dict, applicable: set[str] | None = None) -> list[str]:
    """Campos enviados que NÃO aparecem iguais no que o iFood devolve (`[]` = tudo sincronizado).

    Contexto sem modificador herda a raiz (valor efetivo) e contexto fora do catálogo (`applicable`) não é cobrado."""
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
        if applicable is not None and ctx not in applicable:
            continue
        if "price" in modifier and prop.resolve(item, "price", ctx)["value"] != modifier["price"]["value"]:
            out.append(f"contextModifiers.{ctx}.price")
        if prop.resolve(item, "status", ctx)["value"] != modifier["status"]:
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
