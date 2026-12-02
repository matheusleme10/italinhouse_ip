"""Base para FUTURAS escritas (pausar/reativar). Nenhuma escrita é executada nesta etapa.

Quando existirem, TODA escrita deve passar por `authorize_write` (permissão + lista de lojas liberadas +
flag desligada por padrão) e gerar `audit_write` (antes e depois), sem segredos nem corpo bruto.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import IFoodSettings
from .errors import IFoodError
from .events import emit

WRITE_PERMISSION = "ifood.catalogo.pausar"      # permissão por funcionalidade (login individual); hoje só superadmin/administrador


@dataclass(frozen=True)
class WriteIntent:
    actor: str                  # id/usuário autenticado (nunca senha/token)
    action: str                 # ex.: "item.pause", "item.resume"
    merchant_id: str
    target_id: str              # item/opção
    reason: str = ""


def authorize_write(settings: IFoodSettings, intent: WriteIntent, *, actor_can: bool) -> None:
    if not settings.writes_enabled:
        raise IFoodError("not_allowed", "Escritas no iFood estão desligadas neste ambiente.")
    if not settings.allowed_merchants:
        raise IFoodError("not_allowed", "Escritas exigem uma lista explícita de lojas liberadas (IFOOD_ALLOWED_MERCHANT_IDS).")
    if intent.merchant_id.lower() not in settings.allowed_merchants:
        raise IFoodError("not_allowed", "Loja não liberada para escrita.")
    if not actor_can:
        raise IFoodError("not_allowed", "Usuário sem permissão para alterar o catálogo do iFood.")


def audit_write(intent: WriteIntent, outcome: str, **extra) -> dict:
    return emit("ifood_write_audit", actor=intent.actor, action=intent.action, merchantId=intent.merchant_id,
                targetId=intent.target_id, reason=intent.reason, outcome=outcome, **extra)
