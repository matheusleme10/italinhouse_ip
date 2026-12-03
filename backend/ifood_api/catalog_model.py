"""Validação e montagem dos payloads de ESCRITA do Catalog/Merchant (funções puras, sem rede).

Regras vindas dos critérios oficiais de homologação do Catalog ("Quality and resilience"): título <= 100 caracteres,
descrição <= 500, preço numérico positivo, status só AVAILABLE/UNAVAILABLE — e NENHUM payload inválido é enviado ao iFood.
Contrato dos corpos: OpenAPI oficial do Catalog v2.0 e do Merchant v1.0 (developer.ifood.com.br/en-US/docs/references).

Todos os ids de item/produto/grupo/opção são UUID v4 gerados aqui (o iFood responde 404 a ids fora desse formato).
"""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import IFoodError

STATUSES = ("AVAILABLE", "UNAVAILABLE")
CONTEXTS = ("DEFAULT", "WHITELABEL", "INDOOR")                       # Delivery, Cardápio digital, Salão
GROUP_TYPES = ("OFFER_UNIT", "SPECIFICATION", "INGREDIENTS", "CUTLERY")
LOCALES = {"pt-BR": "Português (Brasil)", "es-CO": "Español (Colombia)", "en-US": "English (US)"}
RESOURCES = ("ITEM", "OPTION")
DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")

MAX_TITLE, MAX_DESCRIPTION, MAX_CODE = 100, 500, 100
MAX_PRICE = Decimal("99999.99")
MAX_GROUPS, MAX_OPTIONS_PER_GROUP, MAX_BATCH = 10, 30, 500
MAX_INTERRUPTION = timedelta(days=7)

_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.I)
_CODE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid4(value: Any) -> bool:
    return isinstance(value, str) and bool(_UUID4.match(value))


class Problems:
    """Acumula erros por campo para devolver todos de uma vez (a tela mostra cada um junto ao campo)."""

    def __init__(self) -> None:
        self.fields: dict[str, str] = {}

    def add(self, field: str, message: str) -> None:
        self.fields.setdefault(field, message)

    def raise_if_any(self) -> None:
        if self.fields:
            first = next(iter(self.fields.values()))
            more = f" (+{len(self.fields) - 1} problema(s))" if len(self.fields) > 1 else ""
            raise IFoodError("validation", f"Dados inválidos: {first}{more}", fields=dict(self.fields))


def text(value: Any, field: str, problems: Problems, *, max_len: int, required: bool = True, multiline: bool = False) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            problems.add(field, "Campo obrigatório.")
        return ""
    if not isinstance(value, str):
        problems.add(field, "Deve ser um texto.")
        return ""
    cleaned = unicodedata.normalize("NFC", value.strip())              # acentos sempre compostos (á, ç, ñ…)
    if not multiline and ("\n" in cleaned or "\r" in cleaned):
        problems.add(field, "Não pode ter quebra de linha.")
    if _CONTROL.search(cleaned):
        problems.add(field, "Contém caracteres de controle inválidos.")
    if len(cleaned) > max_len:
        problems.add(field, f"Máximo de {max_len} caracteres (tem {len(cleaned)}).")
    return cleaned


def price(value: Any, field: str, problems: Problems, *, allow_zero: bool = False, required: bool = True) -> float | None:
    """Número positivo com no máximo 2 casas (aceita "25,90"). `bool` e NaN/Infinity são recusados."""
    if value is None or value == "":
        if required:
            problems.add(field, "Informe o preço.")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        problems.add(field, "O preço deve ser um número.")
        return None
    try:
        number = Decimal(str(value).strip().replace(",", ".")) if isinstance(value, str) else Decimal(repr(value))
    except InvalidOperation:
        problems.add(field, "O preço deve ser um número.")
        return None
    if not number.is_finite():
        problems.add(field, "O preço deve ser um número finito.")
        return None
    if number < 0 or (number == 0 and not allow_zero):
        problems.add(field, "O preço deve ser maior que zero." if not allow_zero else "O preço não pode ser negativo.")
        return None
    if number > MAX_PRICE:
        problems.add(field, f"O preço máximo é {MAX_PRICE}.")
        return None
    if number != number.quantize(Decimal("0.01")):
        problems.add(field, "Use no máximo 2 casas decimais.")
        return None
    return float(number.quantize(Decimal("0.01")))


def status(value: Any, field: str, problems: Problems, *, default: str | None = None) -> str:
    if value is None or value == "":
        if default:
            return default
        problems.add(field, "Informe o status.")
        return ""
    normalized = str(value).strip().upper()
    if normalized not in STATUSES:
        problems.add(field, "Status deve ser AVAILABLE ou UNAVAILABLE.")
        return ""
    return normalized


def context(value: Any, field: str, problems: Problems) -> str:
    normalized = str(value or "").strip().upper()
    if normalized not in CONTEXTS:
        problems.add(field, f"Contexto deve ser um de: {', '.join(CONTEXTS)}.")
        return ""
    return normalized


def uuid_field(value: Any, field: str, problems: Problems, *, required: bool = True) -> str:
    if value in (None, ""):
        if required:
            problems.add(field, "Campo obrigatório.")
        return ""
    if not is_uuid4(value):
        problems.add(field, "Deve ser um UUID v4 (formato exigido pelo iFood).")
        return ""
    return str(value).lower()


def external_code(value: Any, field: str, problems: Problems, *, prefix: str) -> str:
    """Código externo informado (validado) ou gerado, único por operação (o iFood REUSA produtos de mesmo externalCode)."""
    if value in (None, ""):
        return f"{prefix}-{uuid.uuid4().hex[:10]}".upper()
    code = str(value).strip()
    if not _CODE.match(code):
        problems.add(field, "Use letras, números, '-', '_' e '.', até 100 caracteres.")
        return ""
    return code


def integer(value: Any, field: str, problems: Problems, *, minimum: int, maximum: int, default: int | None = None) -> int:
    if value in (None, ""):
        if default is not None:
            return default
        problems.add(field, "Campo obrigatório.")
        return minimum
    if isinstance(value, bool) or not isinstance(value, (int, str)) or (isinstance(value, str) and not value.strip().lstrip("-").isdigit()):
        problems.add(field, "Deve ser um número inteiro.")
        return minimum
    number = int(value)
    if not minimum <= number <= maximum:
        problems.add(field, f"Deve estar entre {minimum} e {maximum}.")
    return number


def as_dict(value: Any, problems: Problems, field: str = "corpo") -> dict:
    if not isinstance(value, dict):
        problems.add(field, "Corpo da requisição inválido.")
        return {}
    return value


def as_list(value: Any, field: str, problems: Problems, *, maximum: int, required: bool = False) -> list:
    if value is None or value == "" or value == []:                    # lista vazia conta como "não informada"
        if required:
            problems.add(field, "Informe ao menos um registro.")
        return []
    if not isinstance(value, list):
        problems.add(field, "Deve ser uma lista.")
        return []
    if len(value) > maximum:
        problems.add(field, f"No máximo {maximum} registros por operação.")
        return []
    return value


# ------------------------------------------------------------------ categorias
def category_create_body(data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    body = {
        "id": new_id(),                                              # id do cliente: repetir a chamada não duplica
        "name": text(d.get("name"), "name", p, max_len=MAX_TITLE),
        "externalCode": external_code(d.get("externalCode"), "externalCode", p, prefix="HML-CAT"),
        "status": status(d.get("status"), "status", p, default="AVAILABLE"),
        "index": integer(d.get("index"), "index", p, minimum=0, maximum=999, default=0),
        "template": "DEFAULT",                                       # PIZZA só se o negócio vender pizza (não aplicável)
    }
    p.raise_if_any()
    return body


def category_update_body(data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    body: dict[str, Any] = {}
    if d.get("name") not in (None, ""):
        body["name"] = text(d.get("name"), "name", p, max_len=MAX_TITLE)
    if d.get("status") not in (None, ""):
        body["status"] = status(d.get("status"), "status", p)
    if d.get("index") not in (None, ""):
        body["index"] = integer(d.get("index"), "index", p, minimum=0, maximum=999)
    if not body:
        p.add("name", "Informe ao menos um campo para atualizar (nome, status ou posição).")
    p.raise_if_any()
    return body


# ------------------------------------------------------------------ itens
def _context_modifiers(raw: Any, base_status: str, p: Problems, field: str) -> list[dict]:
    out, seen = [], set()
    for i, entry in enumerate(as_list(raw, field, p, maximum=len(CONTEXTS))):
        entry = as_dict(entry, p, f"{field}[{i}]")
        ctx = context(entry.get("context") or entry.get("catalogContext"), f"{field}[{i}].context", p)
        if ctx in seen:
            p.add(f"{field}[{i}].context", "Contexto repetido.")
        seen.add(ctx)
        ctx_price = price(entry.get("price"), f"{field}[{i}].price", p, required=False)
        ctx_status = status(entry.get("status"), f"{field}[{i}].status", p, default=base_status)
        if ctx and ctx_price is None and entry.get("status") in (None, ""):
            p.add(f"{field}[{i}].price", "Informe preço e/ou status para este contexto.")
        modifier: dict[str, Any] = {"catalogContext": ctx, "status": ctx_status}
        if ctx_price is not None:
            modifier["price"] = {"value": ctx_price}
        out.append(modifier)
    return out


def item_payload(data: Any, *, code_prefix: str = "HML") -> tuple[dict, dict]:
    """Corpo do `PUT /items` (item + produtos + grupos + opções, sempre os quatro campos) e os ids gerados.

    `data`: categoryId, name, description, price, status, externalCode?, contexts?[{context, price?, status?}],
    optionGroups?[{name, type, min, max, options[{name, price, status?}]}], itemId?/productId? (reaproveitar na edição)."""
    p = Problems()
    d = as_dict(data, p)
    category_id = uuid_field(d.get("categoryId"), "categoryId", p)
    name = text(d.get("name"), "name", p, max_len=MAX_TITLE)
    description = text(d.get("description"), "description", p, max_len=MAX_DESCRIPTION, required=False, multiline=True)
    item_price = price(d.get("price"), "price", p)
    item_status = status(d.get("status"), "status", p, default="AVAILABLE")
    code = external_code(d.get("externalCode"), "externalCode", p, prefix=code_prefix)
    item_id = uuid_field(d.get("itemId"), "itemId", p, required=False) or new_id()
    product_id = uuid_field(d.get("productId"), "productId", p, required=False) or new_id()
    modifiers = _context_modifiers(d.get("contexts"), item_status, p, "contexts")

    products: list[dict] = [{"id": product_id, "name": name, "externalCode": f"{code}-P"[:MAX_CODE], "serving": "NOT_APPLICABLE",
                             "industrialized": False, "optionGroups": []}]
    if description:
        products[0]["description"] = description
    groups_out: list[dict] = []
    options_out: list[dict] = []
    ids_groups: list[dict] = []
    raw_groups = as_list(d.get("optionGroups"), "optionGroups", p, maximum=MAX_GROUPS)
    for g_index, raw in enumerate(raw_groups):
        field = f"optionGroups[{g_index}]"
        group = as_dict(raw, p, field)
        g_name = text(group.get("name"), f"{field}.name", p, max_len=MAX_TITLE)
        g_type = str(group.get("type") or group.get("optionGroupType") or "SPECIFICATION").strip().upper()
        if g_type not in GROUP_TYPES:
            p.add(f"{field}.type", f"Tipo deve ser um de: {', '.join(GROUP_TYPES)}.")
        raw_options = as_list(group.get("options"), f"{field}.options", p, maximum=MAX_OPTIONS_PER_GROUP, required=True)
        g_min = integer(group.get("min"), f"{field}.min", p, minimum=0, maximum=MAX_OPTIONS_PER_GROUP, default=0)
        g_max = integer(group.get("max"), f"{field}.max", p, minimum=1, maximum=MAX_OPTIONS_PER_GROUP, default=1)
        if g_min > g_max:
            p.add(f"{field}.min", "O mínimo não pode ser maior que o máximo.")
        if raw_options and g_min > len(raw_options):
            p.add(f"{field}.min", "O mínimo não pode exceder a quantidade de opções do grupo.")
        group_id, option_ids, ids_options = new_id(), [], []
        for o_index, raw_option in enumerate(raw_options):
            o_field = f"{field}.options[{o_index}]"
            option = as_dict(raw_option, p, o_field)
            o_name = text(option.get("name"), f"{o_field}.name", p, max_len=MAX_TITLE)
            o_price = price(option.get("price"), f"{o_field}.price", p, allow_zero=True)           # adicional grátis é válido
            o_status = status(option.get("status"), f"{o_field}.status", p, default="AVAILABLE")
            option_id, option_product = new_id(), new_id()
            products.append({"id": option_product, "name": o_name, "externalCode": f"{code}-G{g_index + 1}O{o_index + 1}"[:MAX_CODE],
                             "serving": "NOT_APPLICABLE", "industrialized": False})
            options_out.append({"id": option_id, "status": o_status, "index": o_index, "productId": option_product,
                                "price": {"value": o_price if o_price is not None else 0.0}, "fractions": [],
                                "externalCode": f"{code}-G{g_index + 1}O{o_index + 1}"[:MAX_CODE], "contextModifiers": []})
            option_ids.append(option_id)
            ids_options.append({"id": option_id, "productId": option_product, "name": o_name})
        products[0]["optionGroups"].append({"id": group_id, "min": g_min, "max": g_max, "index": g_index})
        groups_out.append({"id": group_id, "name": g_name, "status": "AVAILABLE", "externalCode": f"{code}-G{g_index + 1}"[:MAX_CODE],
                           "index": g_index, "min": g_min, "max": g_max, "optionGroupType": g_type, "optionIds": option_ids})
        ids_groups.append({"id": group_id, "name": g_name, "options": ids_options})
    p.raise_if_any()
    item = {"id": item_id, "type": "DEFAULT", "categoryId": category_id, "status": item_status, "price": {"value": item_price},
            "externalCode": code, "index": 0, "productId": product_id}
    if modifiers:
        item["contextModifiers"] = modifiers
    payload = {"item": item, "products": products, "optionGroups": groups_out, "options": options_out}
    return payload, {"itemId": item_id, "productId": product_id, "externalCode": code, "name": name, "optionGroups": ids_groups}


def language_items(data: Any) -> list[tuple[dict, dict, str]]:
    """Itens do cenário de idiomas: um por idioma (pt-BR, es-CO, en-US), cada um com nome, descrição e PREÇO próprios.
    O Catalog v2 não tem campo de idioma; o idioma vive no texto do item e o código externo leva o sufixo do idioma."""
    p = Problems()
    d = as_dict(data, p)
    category_id = uuid_field(d.get("categoryId"), "categoryId", p)
    base = external_code(d.get("externalCode"), "externalCode", p, prefix="HML-LANG")
    rows = as_list(d.get("languages"), "languages", p, maximum=len(LOCALES), required=True)
    p.raise_if_any()
    out, seen = [], set()
    for index, row in enumerate(rows):
        entry = as_dict(row, p, f"languages[{index}]")
        locale = str(entry.get("locale") or "")
        if locale not in LOCALES or locale in seen:
            p.add(f"languages[{index}].locale", f"Idioma deve ser um de: {', '.join(LOCALES)} (sem repetir).")
        seen.add(locale)
    p.raise_if_any()
    for row in rows:
        locale = row["locale"]
        payload, ids = item_payload({"categoryId": category_id, "name": row.get("name"), "description": row.get("description"),
                                     "price": row.get("price"), "status": row.get("status") or "AVAILABLE",
                                     "externalCode": f"{base}-{locale.upper()}"}, code_prefix="HML-LANG")
        out.append((payload, ids, locale))
    return out


# ------------------------------------------------------------------ preço e status
def item_price_body(item_id: str, data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    uuid_field(item_id, "itemId", p)
    value = price(d.get("price"), "price", p, required=False)
    by_context = []
    for i, entry in enumerate(as_list(d.get("contexts"), "contexts", p, maximum=len(CONTEXTS))):
        entry = as_dict(entry, p, f"contexts[{i}]")
        ctx = context(entry.get("context"), f"contexts[{i}].context", p)
        ctx_price = price(entry.get("price"), f"contexts[{i}].price", p)
        if ctx and ctx_price is not None:
            by_context.append({"value": ctx_price, "catalogContext": ctx})
    if value is None and not by_context:
        p.add("price", "Informe o preço geral e/ou o preço de um contexto.")
    p.raise_if_any()
    body: dict[str, Any] = {"itemId": item_id, "priceByCatalog": by_context}
    if value is not None:
        body["price"] = {"value": value}
    return body


def item_status_body(item_id: str, data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    uuid_field(item_id, "itemId", p)
    general = status(d.get("status"), "status", p) if d.get("status") not in (None, "") else ""
    by_context = []
    for i, entry in enumerate(as_list(d.get("contexts"), "contexts", p, maximum=len(CONTEXTS))):
        entry = as_dict(entry, p, f"contexts[{i}]")
        ctx = context(entry.get("context"), f"contexts[{i}].context", p)
        ctx_status = status(entry.get("status"), f"contexts[{i}].status", p)
        if ctx and ctx_status:
            by_context.append({"status": ctx_status, "catalogContext": ctx})
    if not general and not by_context:
        p.add("status", "Informe o status geral e/ou o de um contexto.")
    p.raise_if_any()
    body: dict[str, Any] = {"itemId": item_id, "statusByCatalog": by_context}
    if general:
        body["status"] = general
    return body


def option_price_body(option_id: str, data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    uuid_field(option_id, "optionId", p)
    value = price(d.get("price"), "price", p, allow_zero=True, required=False)
    by_context = []
    for i, entry in enumerate(as_list(d.get("contexts"), "contexts", p, maximum=len(CONTEXTS))):
        entry = as_dict(entry, p, f"contexts[{i}]")
        ctx = context(entry.get("context"), f"contexts[{i}].context", p)
        ctx_price = price(entry.get("price"), f"contexts[{i}].price", p, allow_zero=True)
        if ctx and ctx_price is not None:
            by_context.append({"value": ctx_price, "catalogContext": ctx})
    if value is None and not by_context:
        p.add("price", "Informe o preço geral e/ou o preço de um contexto.")
    p.raise_if_any()
    body: dict[str, Any] = {"optionId": option_id, "priceByCatalog": by_context}
    if value is not None:
        body["price"] = {"value": value}
    return body


def option_status_body(option_id: str, data: Any) -> dict:
    p = Problems()
    d = as_dict(data, p)
    uuid_field(option_id, "optionId", p)
    general = status(d.get("status"), "status", p) if d.get("status") not in (None, "") else ""
    by_context = []
    for i, entry in enumerate(as_list(d.get("contexts"), "contexts", p, maximum=len(CONTEXTS))):
        entry = as_dict(entry, p, f"contexts[{i}]")
        ctx = context(entry.get("context"), f"contexts[{i}].context", p)
        ctx_status = status(entry.get("status"), f"contexts[{i}].status", p)
        if ctx and ctx_status:
            by_context.append({"status": ctx_status, "catalogContext": ctx})
    if not general and not by_context:
        p.add("status", "Informe o status geral e/ou o de um contexto.")
    p.raise_if_any()
    body: dict[str, Any] = {"optionId": option_id, "statusByCatalog": by_context}
    if general:
        body["status"] = general
    return body


_HINT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def availability_request(kind: str, entity_id: str, data: Any) -> dict:
    """Pedido de pausar/reativar pela listagem: `{action: pause|reactivate, scope: all|<canal>, itemId?, catalogId?}`.

    O corpo do PATCH NÃO vem da tela: o servidor o monta a partir do estado real do item (`availability_ops.plan`). `itemId`
    (dono do adicional) é obrigatório para adicionais, que só podem ser lidos através do item."""
    p = Problems()
    d = as_dict(data, p)
    if kind not in ("item", "option"):
        p.add("kind", "Use item ou option.")
    entity = uuid_field(entity_id, "id", p)
    action = str(d.get("action") or "").strip().lower()
    if action not in ("pause", "reactivate"):
        p.add("action", "Use pause (pausar) ou reactivate (reativar).")
    raw_scope = str(d.get("scope") or "all").strip()
    scope = "all" if raw_scope.lower() == "all" else context(raw_scope, "scope", p)
    owner = uuid_field(d.get("itemId"), "itemId", p, required=(kind == "option"))
    catalog = str(d.get("catalogId") or "").strip()
    if catalog and not _HINT_ID.fullmatch(catalog):
        p.add("catalogId", "Identificador de catálogo inválido.")
    p.raise_if_any()
    return {"kind": kind, "id": entity, "action": action, "scope": scope, "itemId": owner or None, "catalogId": catalog or None}


def batch_body(data: Any, *, kind: str) -> tuple[list[dict], dict]:
    """`PATCH /products/price|status` (assíncrono, devolve batchId). `kind` = "price" | "status".
    Cada entrada identifica o produto por `productId` (UUID v4) ou `externalCode`."""
    p = Problems()
    d = as_dict(data, p)
    entries = as_list(d.get("entries"), "entries", p, maximum=MAX_BATCH, required=True)
    params: dict[str, str] = {}
    if d.get("catalogContext") not in (None, ""):
        params["catalogContext"] = context(d.get("catalogContext"), "catalogContext", p)
    out: list[dict] = []
    for i, raw in enumerate(entries):
        field = f"entries[{i}]"
        entry = as_dict(raw, p, field)
        row: dict[str, Any] = {}
        if entry.get("productId") not in (None, ""):
            row["productId"] = uuid_field(entry.get("productId"), f"{field}.productId", p)
        elif entry.get("externalCode") not in (None, ""):
            row["externalCode"] = external_code(entry.get("externalCode"), f"{field}.externalCode", p, prefix="X")
        else:
            p.add(f"{field}.productId", "Informe productId ou externalCode.")
        if kind == "price":
            row["price"] = {"value": price(entry.get("price"), f"{field}.price", p)}
        else:
            row["status"] = status(entry.get("status"), f"{field}.status", p)
        resources = entry.get("resources") or ["ITEM"]
        if not isinstance(resources, list) or not resources or any(r not in RESOURCES for r in resources):
            p.add(f"{field}.resources", "Use ITEM e/ou OPTION.")
        else:
            row["resources"] = list(dict.fromkeys(resources))
        out.append(row)
    p.raise_if_any()
    return out, params


# ------------------------------------------------------------------ Merchant: pausas e horários
def _parse_dt(value: Any, field: str, p: Problems) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        p.add(field, "Informe data e hora (ISO 8601, ex.: 2026-12-02T14:30:00).")
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        p.add(field, "Data/hora inválida (use ISO 8601, ex.: 2026-12-02T14:30:00).")
        return None
    return parsed


def interruption_body(data: Any, *, now: datetime | None = None) -> dict:
    p = Problems()
    d = as_dict(data, p)
    description = text(d.get("description"), "description", p, max_len=200)
    start = _parse_dt(d.get("start"), "start", p)
    end = _parse_dt(d.get("end"), "end", p)
    if start and end:
        if (start.tzinfo is None) != (end.tzinfo is None):
            p.add("end", "Use o mesmo formato (com ou sem fuso) em início e fim.")
        elif end <= start:
            p.add("end", "O fim deve ser depois do início.")
        elif end - start > MAX_INTERRUPTION:
            p.add("end", "A pausa não pode passar de 7 dias (para fechamento permanente altere o horário de funcionamento).")
        reference = now or datetime.now(timezone.utc)
        if end.tzinfo is not None and end <= reference:
            p.add("end", "O fim da pausa já passou.")
    p.raise_if_any()
    return {"id": new_id(), "description": description, "start": d["start"].strip(), "end": d["end"].strip()}


def opening_hours_body(merchant_id: str, data: Any) -> dict:
    """`PUT /opening-hours` SUBSTITUI todos os horários: os dias não enviados ficam fechados."""
    p = Problems()
    d = as_dict(data, p)
    shifts = as_list(d.get("shifts"), "shifts", p, maximum=70, required=True)
    by_day: dict[str, list[tuple[int, int]]] = {}
    out = []
    for i, raw in enumerate(shifts):
        field = f"shifts[{i}]"
        shift = as_dict(raw, p, field)
        day = str(shift.get("dayOfWeek") or "").upper()
        if day not in DAYS:
            p.add(f"{field}.dayOfWeek", f"Dia deve ser um de: {', '.join(DAYS)}.")
        start = str(shift.get("start") or "")
        if not _TIME.match(start):
            p.add(f"{field}.start", "Use o formato HH:MM:SS (ex.: 09:00:00).")
        duration = integer(shift.get("duration"), f"{field}.duration", p, minimum=1, maximum=1440)
        if day in DAYS and _TIME.match(start):
            begin = int(start[:2]) * 60 + int(start[3:5])
            if begin + duration > 1440:
                p.add(f"{field}.duration", "O turno não pode passar da meia-noite (crie outro turno no dia seguinte).")
            for other_begin, other_end in by_day.get(day, []):
                if begin < other_end and other_begin < begin + duration:
                    p.add(f"{field}.start", "Turnos do mesmo dia não podem se sobrepor.")
            by_day.setdefault(day, []).append((begin, begin + duration))
        out.append({"dayOfWeek": day, "start": start, "duration": duration})
    p.raise_if_any()
    return {"storeId": merchant_id, "shifts": out}


# ------------------------------------------------------------------ agenda de disponibilidade do item (`item.shifts`)
# Contrato (OpenAPI Catalog v2.0, lido em 02/12/2026): `Shift = {startTime, endTime, monday…sunday}`, TODOS obrigatórios; os exemplos
# usam "00:00"–"23:59" e os sete dias `true`. `PATCH /items/{itemId}` é JSON Merge Patch: só o que vier no corpo muda — por isso o
# corpo da agenda leva SOMENTE `shifts` (preço, status, adicionais e demais campos nunca entram). O que a documentação NÃO diz
# (formato além de "HH:mm", virada de meia-noite, sobreposição, máximo de turnos, fuso, como limpar a agenda, datas especiais) NÃO é
# assumido: estas regras são do PORTAL (conservadoras, nada é enviado fora delas) e estão listadas em HOMOLOGACAO_IFOOD.md §5-D e §8-A.
SHIFT_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SHIFT_FIELDS = ("startTime", "endTime", *SHIFT_DAYS)
MAX_SHIFTS = 10                                                         # limite do PORTAL (a documentação não informa máximo)
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_HHMM_READ = re.compile(r"^([01]\d|2[0-3]):[0-5]\d(:00)?$")             # leitura tolera "HH:mm:00"; o ENVIO é sempre "HH:mm"
ITEM_FIELDS_KEPT = ("status", "price", "externalCode", "index", "categoryId", "productId", "contextModifiers")
FLAT_LISTS_KEPT = ("optionGroups", "options", "products")


def _minutes(value: str) -> int:
    return int(value[:2]) * 60 + int(value[3:5])


def shifts_view(raw: Any) -> list[dict] | None:
    """Agenda como o iFood devolve (`item.shifts`), normalizada para comparação: `None` = campo ausente/ilegível,
    `[]` = sem agenda. Ordem dos turnos e segundos "00" não importam; nada além dos campos do contrato é mantido."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        start, end = str(entry.get("startTime") or ""), str(entry.get("endTime") or "")
        if not (_HHMM_READ.match(start) and _HHMM_READ.match(end)):
            return None
        out.append({"startTime": start[:5], "endTime": end[:5], **{day: entry.get(day) is True for day in SHIFT_DAYS}})
    out.sort(key=lambda s: (s["startTime"], s["endTime"], [s[d] for d in SHIFT_DAYS]))
    return out


def item_schedule_body(item_id: str, data: Any) -> dict:
    """Corpo do `PATCH /items/{itemId}` da agenda: SOMENTE `{"shifts": [...]}`. Recusa localmente (nada vai ao iFood) quando:
    o item não é UUID v4; não há turno (limpar a agenda não é documentado); há campo fora do contrato; horário fora de "HH:mm";
    fim <= início (virada de meia-noite não é documentada); nenhum dia marcado; turnos do mesmo dia se sobrepõem."""
    p = Problems()
    d = as_dict(data, p)
    uuid_field(item_id, "itemId", p)
    raw_shifts = d.get("shifts")
    if not isinstance(raw_shifts, list) or not raw_shifts:
        p.add("shifts", "Informe ao menos um turno (o portal não limpa a agenda: a forma de remover turnos não está documentada pelo iFood).")
        raw_shifts = []
    elif len(raw_shifts) > MAX_SHIFTS:
        p.add("shifts", f"No máximo {MAX_SHIFTS} turnos por produto (limite do portal; o iFood não informa um máximo).")
        raw_shifts = []
    by_day: dict[str, list[tuple[int, int]]] = {}
    out: list[dict] = []
    for i, raw in enumerate(raw_shifts):
        field = f"shifts[{i}]"
        shift = as_dict(raw, p, field)
        for extra in sorted(set(shift) - set(SHIFT_FIELDS)):
            p.add(f"{field}.{extra}", "Campo fora do contrato do iFood (turno aceita só startTime, endTime e os dias da semana).")
        start, end = shift.get("startTime"), shift.get("endTime")
        for name, value in (("startTime", start), ("endTime", end)):
            if not isinstance(value, str) or not _HHMM.match(value):
                p.add(f"{field}.{name}", "Use o formato HH:mm, de 00:00 a 23:59 (ex.: 11:00).")
        days = []
        for day in SHIFT_DAYS:
            value = shift.get(day)
            if not isinstance(value, bool):
                p.add(f"{field}.{day}", "Obrigatório: true ou false.")
            elif value:
                days.append(day)
        if shift and not days and all(isinstance(shift.get(day), bool) for day in SHIFT_DAYS):
            p.add(f"{field}.days", "Marque ao menos um dia da semana.")
        if isinstance(start, str) and isinstance(end, str) and _HHMM.match(start) and _HHMM.match(end):
            begin, finish = _minutes(start), _minutes(end)
            if finish <= begin:
                p.add(f"{field}.endTime", "O fim deve ser depois do início (turno que passa da meia-noite não está documentado: crie dois turnos).")
            else:
                for day in days:
                    for other_begin, other_end in by_day.get(day, []):
                        if begin < other_end and other_begin < finish:
                            p.add(f"{field}.startTime", f"Turnos no mesmo dia ({day}) não podem se sobrepor.")
                    by_day.setdefault(day, []).append((begin, finish))
        out.append({"startTime": start, "endTime": end, **{day: shift.get(day) is True for day in SHIFT_DAYS}})
    p.raise_if_any()
    return {"shifts": out}


def schedule_integrity(flat: Any) -> dict[str, str]:
    """Impressão digital dos campos que a agenda NÃO pode alterar (preço, status, código, categoria, contextos, adicionais,
    produtos). Só campos estáveis do contrato; comparar antes e depois do PATCH prova que o merge patch não sobrescreveu nada."""
    item = flat.get("item") if isinstance(flat, dict) and isinstance(flat.get("item"), dict) else {}
    out = {f"item.{k}": json.dumps(item.get(k), sort_keys=True, ensure_ascii=False, default=str) for k in ITEM_FIELDS_KEPT}
    for key in FLAT_LISTS_KEPT:
        out[key] = json.dumps(flat.get(key) if isinstance(flat, dict) else None, sort_keys=True, ensure_ascii=False, default=str)
    return out


def schedule_integrity_diff(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(key for key in before if before[key] != after.get(key))
