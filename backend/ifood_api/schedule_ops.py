"""Desfecho e mensagens da AGENDA de disponibilidade do item (`item.shifts`) — funções puras, sem rede.

Mesma regra das demais operações: o HTTP 200 do PATCH nunca basta. O desfecho sai (1) da leitura posterior do item
(`GET items/{id}/flat`, janela de 2 s) e (2) da comparação dos campos que a agenda NÃO pode alterar (preço, status, código,
categoria, contextos, adicionais, produtos) antes × depois.
"""
from __future__ import annotations

from . import availability_ops as ops

SUCCESS = ops.SUCCESS                                                   # confirmed, unchanged
LABELS = {
    "confirmed": "Agenda salva e confirmada",
    "unchanged": "Nada a alterar",
    "not_confirmed": "Agenda não confirmada",
    "unverified": "Agenda enviada, sem conferência",
    "altered": "Agenda confirmada, mas outros campos mudaram",
}


def decide(*, wrote: bool, verification: dict | None, changed: list[str]) -> str:
    if not wrote:
        return "unchanged"
    confirmed = (verification or {}).get("confirmed")
    if confirmed is False:
        return "not_confirmed"
    if confirmed is None:
        return "unverified"
    return "altered" if changed else "confirmed"


def tone_for(outcome: str, propagation: dict | None) -> str:
    if outcome == "altered":
        return "bad"
    return ops.tone_for(outcome, propagation)


def count_text(count: int) -> str:
    return f"{count} turno" if count == 1 else f"{count} turnos"


def message_for(outcome: str, *, name: str | None, wanted: list[dict], changed: list[str], propagation: dict | None) -> str:
    who = f"«{name}»" if name else "o produto"
    if outcome == "unchanged":
        return f"A agenda de {who} já está exatamente assim no iFood. Nada foi enviado."
    if outcome == "confirmed":
        timing = ""
        if propagation and propagation.get("propagationMs") is not None:
            limit = (propagation.get("limitMs") or 2000) / 1000
            timing = (f" Conferido por leitura posterior em {propagation['propagationMs']} ms (dentro do limite de {limit:g} s)."
                      if propagation.get("withinLimit") else
                      f" Conferido por leitura posterior em {propagation['propagationMs']} ms (FORA do limite de {limit:g} s).")
        return f"A agenda de {who} foi salva ({count_text(len(wanted))}) e conferida no iFood.{timing} Preço, status e adicionais não foram enviados."
    if outcome == "altered":
        return (f"A agenda de {who} foi confirmada, mas outros campos do produto mudaram entre a leitura anterior e a posterior "
                f"({', '.join(changed)}). O portal enviou somente a agenda; pode ter sido uma edição simultânea fora do portal. Confira o produto.")
    if outcome == "not_confirmed":
        return (f"O iFood aceitou a requisição, mas a leitura posterior ainda não mostra a nova agenda de {who}. "
                "Não considere a agenda aplicada; releia o produto e, se persistir, leve ao analista do iFood.")
    return (f"A requisição de agenda de {who} foi enviada, mas não foi possível reler o produto para conferir. "
            "Releia o produto antes de considerar a agenda aplicada.")
