"""Pausar e reativar POR CANAL a partir do estado REAL do item — funções puras (sem rede, sem relógio, sem credenciais).

Por que existe: a reativação só pela raiz (`status: AVAILABLE`) não toca o `contextModifier` do canal (DEFAULT, WHITELABEL,
INDOOR). Um modificador que continua UNAVAILABLE vale mais do que a raiz (regra de herança do iFood), então o item "reativado"
seguia indisponível para o cliente. Aqui o PATCH é montado a partir do que o iFood devolveu (`GET items/{id}/flat`): só vão
os campos que mudam o status EFETIVO dos canais escolhidos, e o resultado é conferido contra a releitura do catálogo.

Nada aqui escreve no iFood: o chamador (`homologation.Homologation.change_availability`) aplica as travas, envia e audita.
"""
from __future__ import annotations

from typing import Any

from . import availability as av
from . import propagation as prop

ACTIONS = {"pause": "UNAVAILABLE", "reactivate": "AVAILABLE"}
ALL = "all"
CONTEXT_LABEL = {"DEFAULT": "Delivery", "WHITELABEL": "Cardápio digital", "INDOOR": "Salão"}
OUTCOMES = ("confirmed", "unchanged", "blocked", "not_confirmed", "unverified")
SUCCESS = ("confirmed", "unchanged")


def channel_label(context: str) -> str:
    return f"{CONTEXT_LABEL[context]} ({context})" if context in CONTEXT_LABEL else context


# ------------------------------------------------------------------ planejamento
def plan(entity: dict, *, action: str, scope: str, contexts: list[str] | None) -> dict:
    """Menor PATCH que muda o status efetivo no escopo pedido.

    `entity` = item (`flat.item`) ou adicional (`flat.options[]`); `scope` = "all" ou um canal; `contexts` = canais do catálogo
    (`None` = não foi possível ler: vale o que o item já tem de modificadores).

    - escopo "all": a raiz muda se for diferente do alvo, e todo canal do catálogo COM modificador de status diferente do alvo
      recebe o alvo (canal sem modificador herda a raiz);
    - escopo de um canal: só esse canal recebe o alvo (a raiz fica como está); em catálogo de um canal só, "este canal" e
      "tudo" são a mesma coisa;
    - modificadores de canais que o catálogo não tem são ignorados (a API não os vende)."""
    target = ACTIONS[action]
    known = [str(c).upper() for c in (contexts or [])]
    if scope != ALL and known == [scope]:
        scope = ALL
    mods = av.context_statuses(entity)
    universe = known or sorted(mods)
    root = prop.resolve(entity, "status")["value"] or None
    before = {name: {"status": view["value"] or None, "source": view["source"]} for name, view in av.context_view(entity, universe).items()
              if name in universe}
    set_root: str | None = None
    by_context: list[dict] = []
    if scope == ALL:
        if root != target:
            set_root = target
        by_context = [{"context": name, "status": target} for name in universe if name in mods and mods[name] != target]
        scoped = list(universe)
    else:
        if (prop.resolve(entity, "status", scope)["value"] or None) != target:
            by_context = [{"context": scope, "status": target}]
        scoped = [scope]
    return {"action": action, "target": target, "scope": scope, "scopeContexts": scoped, "root": set_root, "byContext": by_context,
            "noop": set_root is None and not by_context, "before": {"root": root, "contexts": before}}


def request_data(plan_: dict) -> dict:
    """Plano -> corpo no formato do formulário (`catalog_model.item_status_body` / `option_status_body` o validam)."""
    return {"status": plan_["root"] or "", "contexts": [dict(entry) for entry in plan_["byContext"]]}


# ------------------------------------------------------------------ releitura
def _statuses_match(contexts: dict, plan_: dict) -> bool:
    want = plan_["target"] == "AVAILABLE"
    scoped = plan_["scopeContexts"]
    return bool(scoped) and all(contexts.get(c) and av.is_available(contexts[c]) == want for c in scoped)


def settle_item(entry: dict, plan_: dict, *, primary: str) -> dict:
    """O item como a listagem do iFood o mostra DEPOIS da operação, comparado com o que foi pedido."""
    want = plan_["target"] == "AVAILABLE"
    contexts = dict(entry.get("contexts") or {})
    reasons = list(entry.get("reasons") or [])
    if primary not in plan_["scopeContexts"]:        # o canal principal não era o alvo: o status dele não é efeito desta operação
        reasons = [r for r in reasons if not (r.get("source") == "status" and r.get("scope") == "item")]
    statuses_ok = _statuses_match(contexts, plan_)
    matches = statuses_ok and (not reasons if want else True)
    return {"matches": matches, "remaining": reasons if (want and not matches) else [],
            "view": {"status": entry.get("status"), "rootStatus": entry.get("rootStatus"), "contexts": contexts,
                     "availability": entry.get("availability"), "available": entry.get("available"), "reasons": list(entry.get("reasons") or [])}}


def settle_option(option: dict, plan_: dict, *, primary: str) -> dict:
    want = plan_["target"] == "AVAILABLE"
    contexts = dict(option.get("contexts") or {})
    statuses_ok = _statuses_match(contexts, plan_)
    remaining: list[dict] = []
    if want and statuses_ok and option.get("blockedBy") == "group" and primary in plan_["scopeContexts"]:
        remaining = [{**av.describe_code("OPTION_GROUP_PAUSED"), "source": "status"}]
    elif want and not statuses_ok:
        remaining = [{"code": "OPTION_STATUS_UNAVAILABLE", "kind": av.UNEXPLAINED, "scope": "option", "known": True, "source": "status",
                      "label": "Complemento com status UNAVAILABLE no canal; o iFood não informou o motivo"}]
    matches = statuses_ok and not remaining if want else statuses_ok
    return {"matches": matches, "remaining": remaining,
            "view": {"status": option.get("status"), "rootStatus": option.get("rootStatus"), "contexts": contexts,
                     "availability": option.get("availability"), "available": option.get("available"), "blockedBy": option.get("blockedBy")}}


def find_in_snapshot(snapshot: dict, kind: str, entity_id: str, owner_id: str | None) -> dict | None:
    """Item (ou adicional dentro do item dono) na releitura. `None` = não apareceu na listagem."""
    for item in snapshot.get("items") or []:
        if kind == "item" and item.get("id") == entity_id:
            return item
        if kind == "option" and item.get("id") == owner_id:
            for group in item.get("optionGroups") or []:
                for option in group.get("options") or []:
                    if str(option.get("id")).lower() == str(entity_id).lower():
                        return {**option, "_item": item, "_group": group}
    return None


# ------------------------------------------------------------------ desfecho e mensagem
def propagation_summary(verification: dict | None) -> dict | None:
    if not verification:
        return None
    return {"confirmed": verification.get("confirmed") is True, "withinLimit": bool(verification.get("withinLimit")),
            "propagationMs": verification.get("propagationMs"), "limitMs": verification.get("limitMs"), "verdict": verification.get("verdict")}


def decide(*, wrote: bool, verification: dict | None, settled: dict | None) -> str:
    """O desfecho NUNCA vem só do HTTP 200 do PATCH: precisa da leitura posterior do item e da releitura do catálogo."""
    if wrote:
        confirmed = (verification or {}).get("confirmed")
        if confirmed is False:
            return "not_confirmed"
        if confirmed is None:
            return "unverified"
    if settled is None:
        return "unverified"
    if not settled["matches"]:
        return "blocked"
    return "confirmed" if wrote else "unchanged"


def scope_text(plan_: dict) -> str:
    scoped = plan_["scopeContexts"]
    if plan_["scope"] != ALL:
        return f"no canal {channel_label(plan_['scope'])}"
    if len(scoped) == 1:
        return f"no canal {channel_label(scoped[0])}"
    return "em todos os canais" + (f" ({', '.join(scoped)})" if scoped else "")


def _reasons_text(reasons: list[dict]) -> str:
    return "; ".join(f"{r.get('label') or r.get('code')} ({r.get('code')})" for r in reasons)


def message_for(outcome: str, *, kind: str, name: str | None, plan_: dict, remaining: list[dict], propagation: dict | None,
                problem: str | None = None) -> str:
    """`problem` (só em `unverified`): "listing" = a releitura do catálogo falhou/não listou o item; "verification" = a leitura
    posterior do item não pôde ser feita."""
    noun = "item" if kind == "item" else "adicional"
    label = f"«{name}»" if name else f"o {noun}"
    where = scope_text(plan_)
    reactivate = plan_["action"] == "reactivate"
    state_word = "disponível" if reactivate else "indisponível"
    if outcome == "confirmed":
        done = "Reativado" if reactivate else "Pausado"
        text = f"{done} e confirmado no iFood: {label} está {state_word} {where}."
        if propagation and not propagation.get("withinLimit"):
            text += f" A confirmação veio fora do limite de {int((propagation.get('limitMs') or 2000) / 1000)} s da homologação"
            text += f" ({propagation['propagationMs']} ms)." if propagation.get("propagationMs") is not None else "."
        return text
    if outcome == "unchanged":
        return f"Nada foi alterado: {label} já estava {'disponível' if reactivate else 'pausado'} {where}."
    if outcome == "blocked":
        lead = "O iFood aceitou a alteração" if plan_["noop"] is False else "Nada precisou ser alterado no status"
        if reactivate:
            return f"{lead}, mas {label} continua indisponível: {_reasons_text(remaining) or 'o iFood ainda mostra o status UNAVAILABLE'}."
        return f"{lead}, mas a listagem do iFood ainda mostra {label} disponível {where}."
    if outcome == "not_confirmed":
        return (f"O iFood aceitou a alteração, mas a leitura posterior não confirmou o novo status de {label} dentro do limite de "
                f"{int(((propagation or {}).get('limitMs') or 2000) / 1000)} s. Não dê a operação como concluída: recarregue o catálogo e confira.")
    if problem == "verification":
        return (f"Não foi possível conferir por leitura posterior se a alteração de {label} foi aplicada. "
                "Recarregue o catálogo antes de considerar a operação concluída.")
    return (f"A alteração de {label} foi confirmada no item, mas não foi possível reler o catálogo para conferir a situação final "
            "(restrições da categoria ou do iFood). Recarregue o catálogo antes de considerar a operação concluída.")


def tone_for(outcome: str, propagation: dict | None) -> str:
    if outcome in ("confirmed", "unchanged"):
        return "warn" if (outcome == "confirmed" and propagation and not propagation.get("withinLimit")) else "ok"
    return "bad" if outcome == "not_confirmed" else "warn"
