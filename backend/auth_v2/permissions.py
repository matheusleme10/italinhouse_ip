"""Permissões por papel, exceções (opcionais) e escopo por unidade.

Modelo (duas tabelas):
  usuarios_portal.role        -> papel (resolvido por RoleCatalog; desconhecido = sem permissões)
  usuarios_portal.id_unidades -> ÚNICA fonte das unidades do usuário; reavaliada em TODA requisição
  usuarios_portal.permissoes  -> (coluna JSONB PROPOSTA, opcional) exceções individuais
  unidades.id                 -> valida os IDs; só unidade ATIVA e com identidade CONFIRMADA entra no escopo

Regras: nega por padrão; deny vence grant; permissão crítica nunca vem de JSON; JSON inválido nunca concede.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from .roles import CANONICAL_ROLES, NETWORK_ROLES, RANK, RoleCatalog

UNIT_PERMISSIONS = frozenset({
    "dashboard.ver", "itens.ver", "historico.ver", "alertas.ver", "ranking.ver",
    "ranking.pares_nomeados", "financeiro.ver", "potencial.ver", "relatorios.exportar",
    "precos.ajustar", "usuarios.gerenciar", "ifood.consultar", "ifood.disponibilidade.alterar",
})
NETWORK_PERMISSIONS = frozenset({
    "rede.ver", "sync.status", "sync.disparar", "dados.enviar", "dados.apagar",
    "alertas.ignorar_gerenciar", "notificacoes.gerenciar", "feedback.gerenciar", "auditoria.ver",
    "usuarios.gerenciar_todos", "usuarios.gerenciar_privilegiados", "ifood.administrar", "config.critica",
})
ALL_PERMISSIONS = UNIT_PERMISSIONS | NETWORK_PERMISSIONS
CRITICAL = frozenset({"ifood.disponibilidade.alterar", "dados.apagar", "usuarios.gerenciar_privilegiados",
                      "ifood.administrar", "config.critica"})
NEVER_BY_JSON = frozenset({"usuarios.gerenciar_privilegiados", "config.critica", "dados.apagar", "ifood.administrar"})
IFOOD_WRITE = "ifood.disponibilidade.alterar"

_STORE_READ = {"dashboard.ver", "itens.ver", "historico.ver", "alertas.ver", "ranking.ver",
               "financeiro.ver", "relatorios.exportar"}

ROLE_DEFAULTS: dict[str, frozenset[str]] = {
    "superadmin": frozenset(ALL_PERMISSIONS - {IFOOD_WRITE}),
    "administrador": frozenset(ALL_PERMISSIONS - {IFOOD_WRITE, "usuarios.gerenciar_privilegiados",
                                                  "config.critica", "usuarios.gerenciar"}),
    "gestor_rede": frozenset(_STORE_READ | {"potencial.ver", "ranking.pares_nomeados", "rede.ver", "sync.status"}),
    "franqueado": frozenset(_STORE_READ | {"potencial.ver", "precos.ajustar", "usuarios.gerenciar"}),
    "gerente_loja": frozenset(_STORE_READ | {"precos.ajustar"}),
    "funcionario": frozenset({"dashboard.ver", "itens.ver", "alertas.ver"}),
}
assert set(ROLE_DEFAULTS) == set(CANONICAL_ROLES)


@dataclass(frozen=True)
class AuthzContext:
    catalog: RoleCatalog
    registry: object                     # StableUnitRegistry (identity.py): valid_ids / mapped_unit_ids / unit()
    ifood_write_enabled: bool = False


# ---------------------------------------------------------------- JSONB
_EMPTY = {"grant": set(), "deny": set(), "por_unidade": {}}


def parse_overrides(raw: Any) -> dict:
    """Valida `permissoes`. Qualquer defeito => sem exceções (nunca concede por engano)."""
    if raw is None:
        return {"grant": set(), "deny": set(), "por_unidade": {}}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {"grant": set(), "deny": set(), "por_unidade": {}}
    if not isinstance(raw, dict) or raw.get("v") not in (1, None):
        return {"grant": set(), "deny": set(), "por_unidade": {}}

    def codes(value: Any) -> set[str]:
        return {c for c in value if isinstance(c, str) and c in ALL_PERMISSIONS} if isinstance(value, list) else set()

    por_unidade: dict[int, dict[str, set[str]]] = {}
    if isinstance(raw.get("por_unidade"), dict):
        for key, block in raw["por_unidade"].items():
            if str(key).isdigit() and isinstance(block, dict):
                por_unidade[int(key)] = {"grant": codes(block.get("grant")), "deny": codes(block.get("deny"))}
    return {"grant": codes(raw.get("grant")), "deny": codes(raw.get("deny")), "por_unidade": por_unidade}


# ---------------------------------------------------------------- permissões efetivas
def effective_permissions(user: dict, unit_id: int | None, ctx: AuthzContext) -> frozenset[str]:
    if user.get("is_active") is not True:
        return frozenset()
    role = ctx.catalog.canonical(user.get("role"))
    if role is None:
        return frozenset()
    ov = parse_overrides(user.get("permissoes"))
    allowed: set[str] = set(ROLE_DEFAULTS[role])

    def grantable(code: str) -> bool:
        if code in NEVER_BY_JSON:
            return False
        return code != IFOOD_WRITE or ctx.ifood_write_enabled

    allowed |= {c for c in ov["grant"] if grantable(c)}
    denied = set(ov["deny"])
    if unit_id is not None and unit_id in ov["por_unidade"]:
        block = ov["por_unidade"][unit_id]
        allowed |= {c for c in block["grant"] if grantable(c) and c in UNIT_PERMISSIONS}
        denied |= block["deny"]
    if IFOOD_WRITE in allowed and not ctx.ifood_write_enabled:
        allowed.discard(IFOOD_WRITE)
    return frozenset(allowed - denied)


# ---------------------------------------------------------------- escopo
def raw_unit_ids(user: dict) -> frozenset[int]:
    """`id_unidades` limpo: só inteiros (bool não conta); outro tipo => vazio."""
    raw = user.get("id_unidades")
    if not isinstance(raw, (list, tuple)):
        return frozenset()
    return frozenset(x for x in raw if isinstance(x, int) and not isinstance(x, bool))


def sees_everything(user: dict, ctx: AuthzContext) -> bool:
    if user.get("is_active") is not True:
        return False
    role = ctx.catalog.canonical(user.get("role"))
    return role in ("superadmin", "administrador") or (role == "gestor_rede" and not raw_unit_ids(user))


def authorized_units(user: dict, ctx: AuthzContext) -> frozenset[int]:
    """Unidades que o usuário pode receber, recalculadas a cada chamada.
    Rede total: todas as existentes em unidade_uf. Demais: id_unidades ∩ unidade_uf ∩ unidades com loja VALIDADA."""
    if user.get("is_active") is not True:
        return frozenset()
    role = ctx.catalog.canonical(user.get("role"))
    if role is None:
        return frozenset()
    if sees_everything(user, ctx):
        return ctx.registry.valid_ids
    return raw_unit_ids(user) & ctx.registry.valid_ids & ctx.registry.mapped_unit_ids


def pending_mapping_units(user: dict, ctx: AuthzContext) -> frozenset[int]:
    """Unidades vinculadas ao usuário mas SEM loja validada (não entregues; só para alertar o responsável)."""
    if sees_everything(user, ctx) or ctx.catalog.canonical(user.get("role")) is None:
        return frozenset()
    return (raw_unit_ids(user) & ctx.registry.valid_ids) - ctx.registry.mapped_unit_ids


def can(user: dict, permission: str, unit_id: int | None, ctx: AuthzContext) -> bool:
    if permission in NETWORK_PERMISSIONS:
        return permission in effective_permissions(user, None, ctx)
    if not isinstance(unit_id, int) or isinstance(unit_id, bool) or unit_id not in authorized_units(user, ctx):
        return False
    return permission in effective_permissions(user, unit_id, ctx)


def units_with(user: dict, permission: str, ctx: AuthzContext) -> frozenset[int]:
    return frozenset(u for u in authorized_units(user, ctx) if permission in effective_permissions(user, u, ctx))


# ---------------------------------------------------------------- delegação (gestão de usuários)
class DelegationError(Exception):
    pass


def assignable_roles(actor_role: str) -> list[str]:
    if actor_role == "superadmin":
        return list(CANONICAL_ROLES)
    return [r for r in CANONICAL_ROLES if RANK[r] > RANK[actor_role]]


def can_manage_user(actor: dict, target: dict, ctx: AuthzContext) -> bool:
    arole, trole = ctx.catalog.canonical(actor.get("role")), ctx.catalog.canonical(target.get("role"))
    if actor.get("is_active") is not True or arole is None or trole is None:
        return False
    perms = effective_permissions(actor, None, ctx)
    if arole == "superadmin":
        return "usuarios.gerenciar_privilegiados" in perms or trole != "superadmin"
    if RANK[arole] >= RANK[trole]:
        return False
    if "usuarios.gerenciar_todos" in perms:
        return trole not in ("superadmin", "administrador") or "usuarios.gerenciar_privilegiados" in perms
    mine = authorized_units(actor, ctx)
    if any("usuarios.gerenciar" in effective_permissions(actor, u, ctx) for u in mine):
        return bool(mine & authorized_units(target, ctx))      # só quem compartilha unidade validada com o ator
    return False


def plan_unit_change(actor: dict, target: dict, add: set[int], remove: set[int], ctx: AuthzContext) -> list[int]:
    """Novo `id_unidades` do alvo. Quem não é de rede só mexe nas PRÓPRIAS unidades e só em unidades com loja
    validada. A gravação real deve ser atômica (array_append/array_remove) — ver 10_SQL_Para_Revisao.md."""
    valid = ctx.registry.valid_ids
    if not can_manage_user(actor, target, ctx):
        raise DelegationError("sem permissão sobre este usuário")
    if not (add | remove) <= valid:
        raise DelegationError("unidade inexistente")
    if "usuarios.gerenciar_todos" not in effective_permissions(actor, None, ctx):
        mine = authorized_units(actor, ctx)
        if not (add | remove) <= mine:
            raise DelegationError("unidade fora do seu escopo")
    if add and not add <= ctx.registry.mapped_unit_ids:
        raise DelegationError("unidade sem mapeamento validado de lojas")
    current = [x for x in (target.get("id_unidades") or []) if isinstance(x, int) and not isinstance(x, bool)]
    result = [u for u in current if u not in remove]
    result += [u for u in sorted(add) if u not in result]
    return result


def can_suspend(actor: dict, target: dict, ctx: AuthzContext, *, active_superadmins: int) -> bool:
    if not can_manage_user(actor, target, ctx):
        return False
    if ctx.catalog.canonical(target.get("role")) == "superadmin" and target.get("is_active") is True \
            and active_superadmins <= 1:
        return False                                              # protege o último superadmin
    if "usuarios.gerenciar_todos" in effective_permissions(actor, None, ctx):
        return True
    valid = ctx.registry.valid_ids        # compara os vínculos BRUTOS válidos (inclui unidades ainda sem mapa)
    return (raw_unit_ids(target) & valid) <= (raw_unit_ids(actor) & valid)
