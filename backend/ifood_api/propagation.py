"""Conferência, por leitura posterior, das alterações de preço e status do Catalog — funções puras (sem rede, sem relógio).

Regra do iFood (guia "Gerenciar disponibilidade"): um contexto de venda SEM `contextModifier` herda o valor da raiz do item;
um modificador que não traz o campo (por exemplo, só `status`, sem `price`) também herda a raiz nesse campo. Portanto:

  * o valor EFETIVO de um contexto é o do modificador, quando ele existe e traz o campo, ou o da raiz;
  * só faz sentido conferir os contextos que o catálogo realmente tem (`GET catalogs` → `context[]`): para os demais o iFood
    não guarda modificador nem os vende, e exigir a presença deles gera falso negativo;
  * "pedi o mesmo valor da raiz" e "o iFood não devolveu modificador" são a mesma coisa para o cliente final.

Nada aqui escreve no iFood nem lê credenciais: só recebe o JSON de `GET items/{id}/flat` já lido.
"""
from __future__ import annotations

from typing import Any

CONTEXT_IDS = ("DEFAULT", "WHITELABEL", "INDOOR")


def _status(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _price(raw: Any) -> float | None:
    if isinstance(raw, dict):
        raw = raw.get("value")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return round(float(raw), 2)
    except (TypeError, ValueError):
        return None


_NORMALIZE = {"status": _status, "price": _price}


def _modifier(entity: dict, context: str) -> dict | None:
    for modifier in entity.get("contextModifiers") or []:
        if isinstance(modifier, dict) and _status(modifier.get("catalogContext")) == context:
            return modifier
    return None


def resolve(entity: dict, field: str, context: str | None = None) -> dict:
    """Valor efetivo de `field` ("status" | "price") na raiz (`context=None`) ou em um contexto de venda.

    `source`: "root" (raiz), "modifier" (modificador próprio do contexto) ou "inherited" (contexto sem modificador, ou
    modificador sem o campo: vale a raiz)."""
    normalize = _NORMALIZE[field]
    root = normalize(entity.get(field))
    if context is None:
        return {"value": root, "source": "root"}
    modifier = _modifier(entity, context)
    own = normalize(modifier.get(field)) if modifier else None
    if own not in (None, ""):
        return {"value": own, "source": "modifier"}
    return {"value": root, "source": "inherited"}


def expectations(body: dict, field: str) -> list[dict]:
    """O que o PATCH pediu (raiz e contextos), a partir do corpo enviado ao iFood."""
    out: list[dict] = []
    if field == "status":
        if body.get("status"):
            out.append({"context": None, "field": "status", "expected": _status(body["status"])})
        for entry in body.get("statusByCatalog") or []:
            out.append({"context": _status(entry.get("catalogContext")), "field": "status", "expected": _status(entry.get("status"))})
    else:
        root = _price(body.get("price"))
        if root is not None:
            out.append({"context": None, "field": "price", "expected": root})
        for entry in body.get("priceByCatalog") or []:
            out.append({"context": _status(entry.get("catalogContext")), "field": "price", "expected": _price(entry.get("value"))})
    return out


def evaluate(entity: dict, expected: list[dict], applicable: set[str] | None) -> dict:
    """Compara o que foi pedido com o que o iFood devolveu.

    `applicable` = contextos do catálogo (`None` = não foi possível descobrir: confere todos os pedidos, com herança).
    Contexto pedido que o catálogo não tem fica `skipped="not_applicable"` (não conta nem a favor nem contra).
    `ok` é `None` quando não há nada conferível (por exemplo, só contextos fora do catálogo)."""
    checks: list[dict] = []
    for exp in expected:
        context = exp["context"]
        check: dict[str, Any] = {"scope": "root" if context is None else context, "field": exp["field"], "expected": exp["expected"]}
        if context is not None and applicable is not None and context not in applicable:
            check.update(skipped="not_applicable", ok=None)
        else:
            resolved = resolve(entity, exp["field"], context)
            check.update(observed=resolved["value"], source=resolved["source"], ok=resolved["value"] == exp["expected"])
        checks.append(check)
    judged = [c for c in checks if c["ok"] is not None]
    return {"ok": (all(c["ok"] for c in judged) if judged else None), "checks": checks}


def observe(entity: Any) -> dict | None:
    """Recorte do que o iFood devolveu, só com campos de preço/status (é o que vai para o registro de cada leitura)."""
    if not isinstance(entity, dict):
        return None
    out: dict[str, Any] = {k: entity.get(k) for k in ("id", "status") if k in entity}
    if "price" in entity:
        out["price"] = entity.get("price")
    modifiers = []
    for modifier in entity.get("contextModifiers") or []:
        if isinstance(modifier, dict):
            modifiers.append({k: modifier.get(k) for k in ("catalogContext", "status", "price") if k in modifier})
    out["contextModifiers"] = modifiers
    return out


def notes_for_root_change(entity: dict, expected: list[dict], applicable: set[str] | None) -> list[str]:
    """Avisos sobre contextos que NÃO acompanharam a raiz por terem modificador próprio (a raiz confirmou, o canal não mudou)."""
    notes: list[str] = []
    for exp in expected:
        if exp["context"] is not None:
            continue
        asked_contexts = {e["context"] for e in expected if e["field"] == exp["field"] and e["context"] is not None}
        for modifier in entity.get("contextModifiers") or []:
            if not isinstance(modifier, dict):
                continue
            context = _status(modifier.get("catalogContext"))
            if context in asked_contexts or (applicable is not None and context not in applicable):
                continue
            own = _NORMALIZE[exp["field"]](modifier.get(exp["field"]))
            if own not in (None, "") and own != exp["expected"]:
                label = "status" if exp["field"] == "status" else "preço"
                notes.append(f"O contexto {context} mantém {label} próprio ({own}) e não acompanhou a raiz ({exp['expected']}).")
    return notes


def catalog_contexts(catalogs: list[dict], catalog_id: str | None) -> dict:
    """Contextos de venda que o catálogo tem (`GET catalogs` → `context[]`), ou os de todos os catálogos da loja."""
    chosen = [c for c in catalogs if isinstance(c, dict) and (not catalog_id or str(c.get("catalogId")) == catalog_id)]
    contexts: set[str] = set()
    for catalog in chosen:
        raw = catalog.get("context") or catalog.get("catalogContext") or []
        for value in ([raw] if isinstance(raw, str) else raw):
            if _status(value):
                contexts.add(_status(value))
    known = bool(contexts)
    return {"known": known, "contexts": sorted(contexts), "catalogId": catalog_id or (str(chosen[0].get("catalogId")) if len(chosen) == 1 else None),
            "catalogs": len(chosen), **({} if known else {"reason": "catalog_not_found" if catalog_id and not chosen else "no_contexts"})}
