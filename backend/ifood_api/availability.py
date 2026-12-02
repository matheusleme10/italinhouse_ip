"""Classificação de disponibilidade — funções puras (sem rede).

Fontes oficiais usadas: status AVAILABLE/UNAVAILABLE por nível (categoria, item, grupo de complementos, complemento),
`contextModifiers` por canal (DEFAULT, WHITELABEL, INDOOR) e a lista de itens "não vendáveis" com códigos de restrição.

Tipos (interpretação do portal — a documentação não usa estes nomes):
- manual_pause: alguém pausou (ITEM_PAUSED, CATEGORY_PAUSED, OPTION_GROUP_PAUSED, OPTION_PAUSED). Reversível por escrita.
- temporary: some sozinho quando a condição passa (sem estoque; loja fechada/interrompida).
- restriction: problema de cadastro/regra (violação, preço ausente, grupo sem opção disponível, outros).
Códigos que não conhecemos NÃO são ignorados: viram `restriction` com `known=false` e o código original preservado.
"""
from __future__ import annotations

from typing import Any

MANUAL, TEMPORARY, RESTRICTION = "manual_pause", "temporary", "restriction"
AVAILABLE = "available"
PRECEDENCE = (MANUAL, TEMPORARY, RESTRICTION)       # o que mais interessa agir primeiro

KNOWN_CODES: dict[str, tuple[str, str, str]] = {
    # código: (tipo, escopo, descrição)
    "ITEM_PAUSED": (MANUAL, "item", "Item pausado"),
    "CATEGORY_PAUSED": (MANUAL, "category", "Categoria pausada"),
    "OPTION_GROUP_PAUSED": (MANUAL, "option_group", "Grupo de complementos pausado"),
    "OPTION_PAUSED": (MANUAL, "option", "Complemento pausado"),
    "ITEM_OUT_OF_STOCK": (TEMPORARY, "item", "Item sem estoque"),
    "OPTION_OUT_OF_STOCK": (TEMPORARY, "option", "Complemento sem estoque"),
    "CATEGORY_HAS_VIOLATION": (RESTRICTION, "category", "Categoria com violação de regra do iFood"),
    "ITEM_PRICE_MISSING": (RESTRICTION, "item", "Item sem preço"),
    "OPTION_GROUP_WITHOUT_AVAILABLE_OPTIONS": (RESTRICTION, "option_group", "Grupo sem complemento disponível"),
}


def describe_code(code: str) -> dict:
    code = str(code or "").strip().upper() or "DESCONHECIDO"
    if code in KNOWN_CODES:
        kind, scope, label = KNOWN_CODES[code]
        return {"code": code, "kind": kind, "scope": scope, "label": label, "known": True}
    if code.endswith("_PAUSED"):
        kind, label = MANUAL, "Pausa manual (código não catalogado)"
    elif "OUT_OF_STOCK" in code:
        kind, label = TEMPORARY, "Sem estoque (código não catalogado)"
    else:
        kind, label = RESTRICTION, "Restrição não catalogada"
    scope = ("category" if code.startswith("CATEGORY") else "option_group" if code.startswith("OPTION_GROUP")
             else "option" if code.startswith("OPTION") else "item")
    return {"code": code, "kind": kind, "scope": scope, "label": label, "known": False}


def primary_kind(reasons: list[dict]) -> str:
    kinds = {r["kind"] for r in reasons}
    for kind in PRECEDENCE:
        if kind in kinds:
            return kind
    return AVAILABLE


def is_available(status: Any) -> bool:
    return str(status or "").upper() in {"AVAILABLE", "ACTIVE"}


def context_statuses(node: dict) -> dict[str, str]:
    """{contexto: status} a partir de `contextModifiers` (status por canal)."""
    out: dict[str, str] = {}
    for modifier in node.get("contextModifiers") or []:
        if isinstance(modifier, dict) and modifier.get("catalogContext") and modifier.get("status"):
            out[str(modifier["catalogContext"])] = str(modifier["status"]).upper()
    return out


def effective_status(node: dict, context: str = "DEFAULT") -> str | None:
    """Status do nó no canal indicado (modificador do canal; senão o status geral)."""
    ctx = context_statuses(node)
    if context in ctx:
        return ctx[context]
    status = node.get("status")
    return str(status).upper() if status else None


def derive_reasons(category: dict, item: dict, context: str = "DEFAULT") -> list[dict]:
    """Quando a lista oficial de não vendáveis não está disponível: deduz pausas a partir dos status (inferido)."""
    reasons: list[dict] = []
    if not is_available(category.get("status")) and category.get("status") is not None:
        reasons.append(describe_code("CATEGORY_PAUSED"))
    status = effective_status(item, context)
    if status is not None and not is_available(status):
        reasons.append(describe_code("ITEM_PAUSED"))
    for group in item.get("optionGroups") or []:
        if isinstance(group, dict) and group.get("status") and not is_available(group.get("status")):
            reasons.append(describe_code("OPTION_GROUP_PAUSED"))
            break
    return reasons


def store_reasons(store_status: Any, interruptions: list[dict] | None) -> list[dict]:
    """Indisponibilidade da LOJA (não do item): interrupções programadas/ativas e loja fora do ar."""
    reasons = []
    for interruption in interruptions or []:
        if isinstance(interruption, dict):
            reasons.append({"code": "STORE_INTERRUPTION", "kind": TEMPORARY, "scope": "store",
                            "label": "Loja com interrupção programada/ativa", "known": True,
                            "start": interruption.get("start"), "end": interruption.get("end"),
                            "description": interruption.get("description")})
    return reasons
