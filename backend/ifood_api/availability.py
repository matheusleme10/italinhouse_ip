"""Classificação de disponibilidade — funções puras (sem rede). É a ÚNICA regra de disponibilidade do portal: indicadores,
filtros, listagens e a exportação para comparação usam o `availability` que sai de `classify_item`.

Fontes oficiais usadas: status AVAILABLE/UNAVAILABLE por nível (categoria, item, grupo de complementos, complemento),
`contextModifiers` por canal (DEFAULT, WHITELABEL, INDOOR) e a lista de itens "não vendáveis" com códigos de restrição.

Regras (guia "Gerenciar disponibilidade" e Fundamentals do iFood):
- um contexto SEM modificador herda o status da raiz; um modificador sem `status` também herda a raiz;
- o status EFETIVO de um item é o do canal avaliado (DEFAULT quando o catálogo o tem), nunca só o da raiz;
- `unsellableItems` só dá evidência POSITIVA de que algo não é vendável. Ausência nessa lista NÃO prova que o item é vendável:
  o status efetivo, o status da categoria e as demais restrições também contam;
- indisponibilidade CONFIRMADA (status UNAVAILABLE do iFood) sem código de motivo é `unexplained`: não se presume pausa manual
  (o status também muda por estoque zerado, regras da categoria etc.). Sem nenhum dado de status, o item é `unknown`.

Tipos (interpretação do portal — a documentação não usa estes nomes):
- manual_pause: o iFood devolveu um código de pausa (ITEM_PAUSED, CATEGORY_PAUSED, OPTION_GROUP_PAUSED, OPTION_PAUSED).
- temporary: some sozinho quando a condição passa (sem estoque; loja fechada/interrompida).
- restriction: problema de cadastro/regra (violação, preço ausente, grupo sem opção disponível, outros).
- unexplained: status UNAVAILABLE confirmado, motivo não informado.
- unknown: não há como afirmar (sem status e sem restrições).
Códigos que não conhecemos NÃO são ignorados: viram `restriction` com `known=false` e o código original preservado.
"""
from __future__ import annotations

from typing import Any

from . import propagation as prop

MANUAL, TEMPORARY, RESTRICTION = "manual_pause", "temporary", "restriction"
UNEXPLAINED, UNKNOWN = "unexplained", "unknown"
AVAILABLE = "available"
PRECEDENCE = (MANUAL, TEMPORARY, RESTRICTION, UNEXPLAINED)   # indisponibilidade confirmada: o que mais interessa agir primeiro
KINDS = (AVAILABLE, *PRECEDENCE, UNKNOWN)

KNOWN_CODES: dict[str, tuple[str, str, str]] = {
    # código: (tipo, escopo, descrição)
    "ITEM_PAUSED": (MANUAL, "item", "Item pausado"),
    "CATEGORY_PAUSED": (MANUAL, "category", "Categoria pausada"),
    "OPTION_GROUP_PAUSED": (MANUAL, "option_group", "Grupo de complementos pausado"),
    "OPTION_PAUSED": (MANUAL, "option", "Complemento pausado"),
    "ITEM_OUT_OF_STOCK": (TEMPORARY, "item", "Item sem estoque"),
    "OPTION_OUT_OF_STOCK": (TEMPORARY, "option", "Complemento sem estoque"),
    "CATEGORY_HAS_VIOLATION": (RESTRICTION, "category", "Categoria com violação de regra do iFood"),
    "HAS_VIOLATION": (RESTRICTION, "category", "Categoria com violação de regra do iFood"),       # `restrictions` da categoria (OpenAPI)
    "ITEM_HAS_VIOLATION": (RESTRICTION, "item", "Item com violação de regra do iFood"),
    "ITEM_PRICE_MISSING": (RESTRICTION, "item", "Item sem preço"),
    "OPTION_GROUP_WITHOUT_AVAILABLE_OPTIONS": (RESTRICTION, "option_group", "Grupo sem complemento disponível"),
}

# Estados (não códigos) que o portal sintetiza a partir do campo `status` do iFood quando NÃO há código de motivo.
STATUS_REASONS = {
    "item": ("ITEM_STATUS_UNAVAILABLE", "Item com status UNAVAILABLE no canal; o iFood não informou o motivo"),
    "category": ("CATEGORY_STATUS_UNAVAILABLE", "Categoria com status UNAVAILABLE; o iFood não informou o motivo"),
}


def describe_code(code: str) -> dict:
    code = str(code or "").strip().upper() or "DESCONHECIDO"
    if code in KNOWN_CODES:
        kind, scope, label = KNOWN_CODES[code]
        return {"code": code, "kind": kind, "scope": scope, "label": label, "known": True, "source": "ifood"}
    if code.endswith("_PAUSED"):
        kind, label = MANUAL, "Pausa manual (código não catalogado)"
    elif "OUT_OF_STOCK" in code:
        kind, label = TEMPORARY, "Sem estoque (código não catalogado)"
    else:
        kind, label = RESTRICTION, "Restrição não catalogada"
    scope = ("category" if code.startswith("CATEGORY") else "option_group" if code.startswith("OPTION_GROUP")
             else "option" if code.startswith("OPTION") else "item")
    return {"code": code, "kind": kind, "scope": scope, "label": label, "known": False, "source": "ifood"}


def status_reason(scope: str, status: Any = None) -> dict:
    """Indisponibilidade CONFIRMADA pelo status, sem código de motivo do iFood (`source="status"`, tipo `unexplained`)."""
    code, label = STATUS_REASONS[scope]
    return {"code": code, "kind": UNEXPLAINED, "scope": scope, "label": label, "known": True, "source": "status",
            "status": str(status or "").upper() or None}


def primary_kind(reasons: list[dict]) -> str:
    kinds = {r["kind"] for r in reasons}
    for kind in PRECEDENCE:
        if kind in kinds:
            return kind
    return AVAILABLE


def is_available(status: Any) -> bool:
    return str(status or "").upper() in {"AVAILABLE", "ACTIVE"}


def context_statuses(node: dict) -> dict[str, str]:
    """{contexto: status} a partir de `contextModifiers` (só os modificadores que trazem `status`)."""
    out: dict[str, str] = {}
    for modifier in node.get("contextModifiers") or []:
        if isinstance(modifier, dict) and modifier.get("catalogContext") and modifier.get("status"):
            out[str(modifier["catalogContext"]).upper()] = str(modifier["status"]).upper()
    return out


def effective_status(node: dict, context: str = "DEFAULT") -> str | None:
    """Status do nó no canal indicado: o do modificador do canal, senão (herança) o da raiz. `None` = sem status algum."""
    return prop.resolve(node, "status", context)["value"] or None


# ------------------------------------------------------------------ contextos do catálogo
def catalog_contexts(catalog: dict | None) -> list[str]:
    """Contextos de venda do catálogo avaliado (`GET catalogs` → `context[]`); sem informação, assume DEFAULT."""
    raw = (catalog or {}).get("context") or (catalog or {}).get("catalogContext") or []
    raw = [raw] if isinstance(raw, str) else raw
    contexts = list(dict.fromkeys(str(c).strip().upper() for c in raw if c))
    return contexts or ["DEFAULT"]


def primary_context(contexts: list[str]) -> str:
    """Canal usado na classificação: DEFAULT (delivery) quando o catálogo o tem; senão o primeiro contexto do catálogo."""
    return "DEFAULT" if "DEFAULT" in contexts else contexts[0]


def context_view(node: dict, contexts: list[str]) -> dict[str, dict]:
    """{contexto: {status, source}} com herança da raiz, para os contextos do catálogo e os que têm modificador de status."""
    names = list(dict.fromkeys([*contexts, *context_statuses(node)]))
    return {name: prop.resolve(node, "status", name) for name in names}


# ------------------------------------------------------------------ restrições devolvidas por unsellableItems
def _list(value: Any, key: str | None = None) -> list:
    if isinstance(value, dict) and key:
        value = value.get(key)
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _code_of(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return str(entry.get("code") or entry.get("restriction") or entry.get("type") or entry.get("reason") or "")
    return ""


def _describe_all(restrictions: Any) -> list[dict]:
    codes = [_code_of(r) for r in (restrictions if isinstance(restrictions, list) else [])]
    return [describe_code(c) for c in dict.fromkeys(c for c in codes if c)]


class UnsellableIndex:
    """`GET catalogs/{id}/unsellableItems` indexado para casar com a listagem de categorias (OpenAPI do iFood):

        {categories: [{id, status, template, restrictions[], unsellableItems: [{id, productId, restrictions[]}],
                       unsellablePizzaItems: {toppings|crusts|edges|sizes: [{id, restrictions[]}]}}]}

    Uma categoria pode aparecer SÓ com `restrictions` (sem itens listados): as restrições valem para todos os itens dela.
    O casamento é por id do item; sem acerto, por (categoria, productId). Entradas sem correspondência são contadas
    (`reconciliation`) para que um desencontro de IDs apareça em vez de virar "disponível" silenciosamente."""

    def __init__(self, payload: Any = None):
        self.items: dict[str, list[dict]] = {}
        self.item_category: dict[str, str] = {}
        self.by_product: dict[tuple[str, str], list[dict]] = {}
        self.product_ids: dict[str, set[str]] = {}
        self.categories: dict[str, list[dict]] = {}
        self.entry_ids: list[str] = []
        self.matched_items: set[str] = set()
        self.matched_categories: set[str] = set()
        self.matched_by_product = 0
        for category in _list(payload, "categories") if isinstance(payload, dict) else _list(payload):
            cid = str(category.get("id") or "")
            if cid:
                self.categories[cid] = _describe_all(category.get("restrictions"))
            entries = list(_list(category, "unsellableItems"))
            pizza = category.get("unsellablePizzaItems")
            if isinstance(pizza, dict):
                for part in pizza.values():
                    entries += _list(part)
            for entry in entries:
                item_id = str(entry.get("id") or entry.get("itemId") or "")
                reasons = _describe_all(entry.get("restrictions"))
                product_id = str(entry.get("productId") or "")
                if item_id:
                    self.items[item_id] = reasons
                    self.item_category[item_id] = cid
                    self.entry_ids.append(item_id)
                if product_id:
                    self.by_product[(cid, product_id)] = reasons
                    self.product_ids.setdefault(product_id, set()).add(item_id)

    def for_item(self, category_id: str, item_id: str, product_id: str) -> tuple[list[dict], str | None]:
        """(restrições do item, como casou: "id" | "product" | None) — sem as restrições da categoria."""
        if item_id and item_id in self.items:
            self.matched_items.add(item_id)
            return self.items[item_id], "id"
        key = (category_id, product_id)
        if product_id and key in self.by_product:
            self.matched_by_product += 1
            self.matched_items.update(self.product_ids.get(product_id, set()))
            return self.by_product[key], "product"
        return [], None

    def for_category(self, category_id: str, item_id: str) -> list[dict]:
        """Restrições da categoria (a listada com o mesmo id da listagem e a que o iFood associou ao item)."""
        out: list[dict] = []
        for cid in dict.fromkeys([category_id, self.item_category.get(item_id, "")]):
            if cid in self.categories:
                self.matched_categories.add(cid)
                out += self.categories[cid]
        return list({r["code"]: r for r in out}.values())

    def reconciliation(self) -> dict:
        unmatched_items = [i for i in dict.fromkeys(self.entry_ids) if i not in self.matched_items]
        unmatched_categories = [c for c in self.categories if c not in self.matched_categories]
        return {"unsellableEntries": len(set(self.entry_ids)), "matchedEntries": len(set(self.entry_ids)) - len(unmatched_items),
                "matchedByProduct": self.matched_by_product, "unmatchedEntries": unmatched_items[:20],
                "unmatchedCategories": unmatched_categories[:20]}


# ------------------------------------------------------------------ a regra única
def classify_item(item: dict, category: dict, *, contexts: list[str], unsellable: UnsellableIndex | None) -> dict:
    """Classifica UM item no canal principal do catálogo. Devolve os campos de disponibilidade do snapshot.

    `unsellable=None` significa "a lista oficial não pôde ser lida": nenhuma restrição conhecida, só os status."""
    primary = primary_context(contexts)
    item_id = str(item.get("id") or item.get("itemId") or "")
    product_id = str(item.get("productId") or ((item.get("products") or [{}])[0] or {}).get("id") or "")
    category_id = str(category.get("id") or "")

    root = prop.resolve(item, "status")["value"] or None
    views = context_view(item, contexts)
    view = views.get(primary) or prop.resolve(item, "status", primary)
    status = view["value"] or None

    ifood: list[dict] = []
    matched_by = None
    if unsellable is not None:
        listed, matched_by = unsellable.for_item(category_id, item_id, product_id)
        ifood = list({r["code"]: r for r in [*listed, *unsellable.for_category(category_id, item_id)]}.values())

    reasons = list(ifood)
    if status and not is_available(status) and not any(r["scope"] == "item" for r in ifood):
        reasons.append(status_reason("item", status))
    cat_status = category.get("status")
    if cat_status and not is_available(cat_status) and not any(r["scope"] == "category" for r in ifood):
        reasons.append(status_reason("category", cat_status))

    if reasons:
        kind = primary_kind(reasons)
    elif not status:
        kind = UNKNOWN                      # sem status e sem restrição: NÃO se presume disponível
    else:
        kind = AVAILABLE
    effective = {name: v["value"] or None for name, v in views.items()}
    return {
        "status": status, "rootStatus": root, "statusContext": primary, "statusSource": view["source"],
        "contexts": effective, "contextDetail": {name: {"status": v["value"] or None, "source": v["source"]} for name, v in views.items()},
        "partialContexts": len({s for s in effective.values() if s}) > 1,
        "rootDiffersFromContext": bool(root and status and root != status),
        "reasons": reasons,
        "reasonsSource": "ifood" if ifood else ("status" if reasons else "none"),
        "matchedBy": matched_by,
        "availability": kind, "available": kind == AVAILABLE,
        "evidence": "ifood_restriction" if ifood else ("status" if status else "no_data"),
    }


def classify_option(option: dict, group: dict, *, contexts: list[str]) -> dict:
    """Complemento: mesma regra de status efetivo por canal, somada ao status do grupo. Não existe lista oficial de
    complementos não vendáveis; o que não tem status é `unknown` (nunca "disponível" por omissão)."""
    primary = primary_context(contexts)
    view = prop.resolve(option, "status", primary)
    status = view["value"] or None
    group_status = prop.resolve(group, "status", primary)["value"] or None
    blocked_by = None
    if status and not is_available(status):
        blocked_by = "option"
    elif group_status and not is_available(group_status):
        blocked_by = "group"
    if blocked_by:
        kind, available = UNEXPLAINED, False
    elif not status:
        kind, available = UNKNOWN, None
    else:
        kind, available = AVAILABLE, True
    return {"status": status, "rootStatus": prop.resolve(option, "status")["value"] or None, "statusSource": view["source"],
            "groupStatus": group_status, "blockedBy": blocked_by, "availability": kind, "available": available,
            "contexts": {name: v["value"] or None for name, v in context_view(option, contexts).items()}}


def store_reasons(store_status: Any, interruptions: list[dict] | None) -> list[dict]:
    """Indisponibilidade da LOJA (não do item): interrupções programadas/ativas e loja fora do ar."""
    reasons = []
    for interruption in interruptions or []:
        if isinstance(interruption, dict):
            reasons.append({"code": "STORE_INTERRUPTION", "kind": TEMPORARY, "scope": "store",
                            "label": "Loja com interrupção programada/ativa", "known": True, "source": "ifood",
                            "start": interruption.get("start"), "end": interruption.get("end"),
                            "description": interruption.get("description")})
    return reasons
