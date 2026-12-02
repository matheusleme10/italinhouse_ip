"""Gestão de Usuários e Acessos (regras de delegação aplicadas NO SERVIDOR).

* Ninguém vê senha ou hash: as linhas devolvidas passam por `view_user`.
* Superadmin/administrador gerenciam por papel (RANK); franqueado gerencia só quem compartilha unidade confirmada.
* Escritas exigem `AUTH_V2_DB_WRITES_ENABLED` (autorização do responsável pelo banco); sem isso => WritesDisabled.
* Permissões individuais por funcionalidade só existem se a coluna `permissoes` existir; senão o recurso fica
  BLOQUEADO (FeatureBlocked) — nunca improvisado.
"""
from __future__ import annotations

import re
from typing import Iterable

from .. import passwords as pw
from ..permissions import (ALL_PERMISSIONS, CRITICAL, NEVER_BY_JSON, DelegationError, assignable_roles,
                           authorized_units, can_manage_user, can_suspend, effective_permissions, parse_overrides,
                           plan_unit_change, raw_unit_ids)
from ..repository_pg import FeatureBlocked
from ..roles import CANONICAL_ROLES
from .auth_service import AuthError, Session

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")


class AdminError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def view_user(row: dict, rt, *, unit_names: dict[int, str] | None = None) -> dict:
    role = rt.settings.roles.resolve(row.get("role"))
    units = sorted(raw_unit_ids(row))
    return {
        "id": row["id"], "username": row.get("username"), "email": row.get("email"),
        "nome": row.get("nome_completo"), "telefone": row.get("telefone"),
        "role": role.canonical, "roleValid": role.usable, "roleNeedsFix": role.needs_data_fix,
        "isActive": row.get("is_active") is True, "isFirstLogin": row.get("is_first_login") is True,
        "unitIds": units, "units": [{"id": u, "name": (unit_names or {}).get(u)} for u in units],
        "permissionOverrides": _overrides_view(row),
    }


def _overrides_view(row: dict) -> dict | None:
    if "permissoes" not in row:
        return None
    ov = parse_overrides(row.get("permissoes"))
    return {"grant": sorted(ov["grant"]), "deny": sorted(ov["deny"])}


class AdminService:
    def __init__(self, rt):
        self.rt = rt

    # ---------------------------------------------------------------- util
    @property
    def ctx(self):
        return self.rt.ctx()

    def _actor_row(self, actor: Session) -> dict:
        row = self.rt.users.get_by_id(actor.user["id"])
        if row is None:
            raise AuthError()
        return row

    def _require_manage_access(self, actor_row: dict) -> None:
        ctx = self.ctx
        perms = effective_permissions(actor_row, None, ctx)
        if not ({"usuarios.gerenciar_todos"} & perms) and not any(
                "usuarios.gerenciar" in effective_permissions(actor_row, u, ctx) for u in authorized_units(actor_row, ctx)):
            raise AdminError("proibido", "Sem permissão para gerenciar usuários.", 403)

    def _target(self, actor_row: dict, user_id: object) -> dict:
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            raise AdminError("nao_encontrado", "Usuário não encontrado.", 404)
        target = self.rt.users.get_by_id(user_id)
        if target is None or not can_manage_user(actor_row, target, self.ctx):
            raise AdminError("nao_encontrado", "Usuário não encontrado.", 404)       # 404 uniforme: sem enumeração
        return target

    def _unit_names(self) -> dict[int, str]:
        reg = self.rt.registry()
        return {uid: reg.unit(uid).nome_operacional for uid in reg.valid_ids}

    def _emit(self, type_: str, actor_row: dict, **fields) -> None:
        self.rt.events.emit(type_, por=actor_row["id"], **fields)

    # ---------------------------------------------------------------- leitura
    def overview(self, actor: Session) -> dict:
        row = self._actor_row(actor)
        self._require_manage_access(row)
        ctx = self.ctx
        reg = ctx.registry
        users = [u for u in self.rt.users.list_users() if can_manage_user(row, u, ctx) or u["id"] == row["id"]]
        names = self._unit_names()
        network = "usuarios.gerenciar_todos" in effective_permissions(row, None, ctx)
        mine = reg.valid_ids if network else authorized_units(row, ctx)
        arole = ctx.catalog.canonical(row.get("role"))
        return {
            "users": [view_user(u, self.rt, unit_names=names) for u in users],
            "units": [{"id": u, "name": names.get(u), "brand": reg.unit(u).marca} for u in sorted(mine)],
            "assignableRoles": assignable_roles(arole) if arole else [],
            "permissionCatalog": sorted(ALL_PERMISSIONS - NEVER_BY_JSON),
            "capabilities": {
                "writesEnabled": bool(self.rt.users.writes_enabled),
                "permissionOverrides": "permissoes" in self.rt.users.capabilities,
                "email": "email" in self.rt.users.capabilities,
                "unitsRegistryReady": reg.ready,
            },
            "diagnostics": {"unidadesBloqueadas": len(reg.blocked), "motivoRegistro": reg.not_ready_reason},
        }

    def audit_log(self, actor: Session, limit: int = 200) -> list[dict]:
        row = self._actor_row(actor)
        if "auditoria.ver" not in effective_permissions(row, None, self.ctx):
            raise AdminError("proibido", "Sem permissão para ver o histórico.", 403)
        return self.rt.audit.recent(max(1, min(int(limit), 500)))

    # ---------------------------------------------------------------- criação
    def create_user(self, actor: Session, data: dict) -> dict:
        row = self._actor_row(actor)
        self._require_manage_access(row)
        ctx = self.ctx
        username = str(data.get("username") or "").strip().lower()
        email = str(data.get("email") or "").strip().lower() or None
        role = data.get("role")
        if not USERNAME_RE.fullmatch(username):
            raise AdminError("usuario_invalido", "Usuário inválido (3–40 letras minúsculas, números, ponto, hífen ou _).")
        if email is not None and not EMAIL_RE.fullmatch(email):
            raise AdminError("email_invalido", "E-mail inválido.")
        if email and "email" not in self.rt.users.capabilities:
            raise FeatureBlocked("coluna de e-mail inexistente")
        arole = ctx.catalog.canonical(row.get("role"))
        if role not in assignable_roles(arole or ""):
            raise AdminError("papel_proibido", "Você não pode atribuir este perfil.", 403)
        units = self._int_list(data.get("unitIds"))
        self._check_new_units(row, role, units)
        if self.rt.users.get_by_login(username) or (email and self.rt.users.get_by_login(email)):
            raise AdminError("duplicado", "Usuário ou e-mail já cadastrado.", 409)
        fields = {"username": username, "role": ctx.catalog.db_value_for(role) if hasattr(ctx.catalog, "db_value_for") else role,
                  "password_hash": pw.random_unusable_hash(), "is_active": True, "is_first_login": True,
                  "id_unidades": units}
        if email:
            fields["email"] = email
        if data.get("nome") and "nome_completo" in self.rt.users.capabilities:
            fields["nome_completo"] = str(data["nome"]).strip()[:120]
        created = self.rt.users.create_user(fields)
        self._emit("usuario_criado", row, user_id=created["id"], papel=role, unidades=units)
        return created

    def _check_new_units(self, actor_row: dict, role: str, units: list[int]) -> None:
        ctx = self.ctx
        reg = ctx.registry
        if not set(units) <= reg.valid_ids:
            raise AdminError("unidade_invalida", "Unidade inexistente ou ainda não confirmada.")
        if "usuarios.gerenciar_todos" in effective_permissions(actor_row, None, ctx):
            return
        mine = authorized_units(actor_row, ctx)
        if not set(units) <= mine or not units:
            raise AdminError("unidade_fora_do_escopo", "Unidade fora do seu escopo.", 403)
        if any("usuarios.gerenciar" not in effective_permissions(actor_row, u, ctx) for u in units):
            raise AdminError("proibido", "Sem permissão de gestão nestas unidades.", 403)

    @staticmethod
    def _int_list(value: object) -> list[int]:
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(x, int) or isinstance(x, bool) for x in value):
            raise AdminError("unidade_invalida", "Lista de unidades inválida.")
        return sorted(set(value))

    # ---------------------------------------------------------------- alterações
    def update_user(self, actor: Session, user_id: object, data: dict) -> dict:
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        ctx = self.ctx
        changes: dict = {}
        if "role" in data:
            arole = ctx.catalog.canonical(row.get("role"))
            if data["role"] not in assignable_roles(arole or ""):
                raise AdminError("papel_proibido", "Você não pode atribuir este perfil.", 403)
            if target["id"] == row["id"]:
                raise AdminError("proibido", "Você não pode alterar o próprio perfil.", 403)
            if (ctx.catalog.canonical(target.get("role")) == "superadmin" and target.get("is_active") is True
                    and data["role"] != "superadmin" and self._active_superadmins() <= 1):
                raise AdminError("ultimo_superadmin", "Não é possível rebaixar o último superadmin ativo.", 409)
            changes["role"] = ctx.catalog.db_value_for(data["role"])
        if "email" in data:
            email = str(data["email"] or "").strip().lower() or None
            if email and not EMAIL_RE.fullmatch(email):
                raise AdminError("email_invalido", "E-mail inválido.")
            if "email" not in self.rt.users.capabilities:
                raise FeatureBlocked("coluna de e-mail inexistente")
            other = self.rt.users.get_by_login(email) if email else None
            if other and other["id"] != target["id"]:
                raise AdminError("duplicado", "E-mail já cadastrado.", 409)
            changes["email"] = email
        for key, col in (("nome", "nome_completo"), ("telefone", "telefone")):
            if key in data:
                if col not in self.rt.users.capabilities:
                    raise FeatureBlocked(f"coluna inexistente: {col}")
                changes[col] = (str(data[key]).strip()[:120] or None) if data[key] is not None else None
        if not changes:
            raise AdminError("nada_a_alterar", "Nenhuma alteração válida.")
        self.rt.users.update_user(target["id"], changes)
        if "role" in changes:
            self.rt.security.set_valid_after(target["id"], self.rt.clock())     # perfil mudou: reautentica
            self._emit("papel_alterado", row, user_id=target["id"], papel_antes=str(target.get("role")), papel_depois=changes["role"])
        else:
            self._emit("usuario_atualizado", row, user_id=target["id"], campos=sorted(changes))
        return self.rt.users.get_by_id(target["id"]) or {}

    def set_units(self, actor: Session, user_id: object, units: object) -> dict:
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        wanted = set(self._int_list(units))
        current = set(raw_unit_ids(target))
        try:
            new_list = plan_unit_change(row, target, wanted - current, current - wanted, self.ctx)
        except DelegationError as exc:
            raise AdminError("unidade_fora_do_escopo", str(exc), 403) from None
        self.rt.users.update_user(target["id"], {"id_unidades": new_list})
        self._emit("unidades_alteradas", row, user_id=target["id"], unidades_antes=sorted(current), unidades_depois=new_list)
        return self.rt.users.get_by_id(target["id"]) or {}

    def set_active(self, actor: Session, user_id: object, active: bool) -> dict:
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        if target["id"] == row["id"]:
            raise AdminError("proibido", "Você não pode suspender a própria conta.", 403)
        if not active and not can_suspend(row, target, self.ctx, active_superadmins=self._active_superadmins()):
            raise AdminError("proibido", "Não é possível suspender este usuário.", 403)
        self.rt.users.update_user(target["id"], {"is_active": bool(active)})
        if not active:
            self.rt.security.set_valid_after(target["id"], self.rt.clock())
        self._emit("usuario_reativado" if active else "usuario_suspenso", row, user_id=target["id"])
        return self.rt.users.get_by_id(target["id"]) or {}

    def set_permissions(self, actor: Session, user_id: object, grant: object, deny: object) -> dict:
        if "permissoes" not in self.rt.users.capabilities:
            raise FeatureBlocked("coluna `permissoes` inexistente")
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        if "usuarios.gerenciar_todos" not in effective_permissions(row, None, self.ctx):
            raise AdminError("proibido", "Somente a gestão da rede altera permissões individuais.", 403)

        def clean(value: object) -> list[str]:
            if not isinstance(value, list):
                raise AdminError("permissao_invalida", "Lista de permissões inválida.")
            out = []
            for code in value:
                if code not in ALL_PERMISSIONS or code in NEVER_BY_JSON or code in CRITICAL:
                    raise AdminError("permissao_invalida", f"Permissão não concedível individualmente: {code}")
                out.append(code)
            return sorted(set(out))
        g, d = clean(grant), clean(deny)
        if set(g) & set(d):
            raise AdminError("permissao_invalida", "Uma permissão não pode ser concedida e negada ao mesmo tempo.")
        self.rt.users.update_user(target["id"], {"permissoes": {"v": 1, "grant": g, "deny": d}})
        self._emit("permissoes_alteradas", row, user_id=target["id"], concedidas=g, negadas=d)
        return self.rt.users.get_by_id(target["id"]) or {}

    # ---------------------------------------------------------------- sessões e redefinição
    def issue_reset_link(self, actor: Session, user_id: object) -> dict:
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        if target["id"] == row["id"]:
            raise AdminError("proibido", "Use a troca de senha para a própria conta.", 403)
        try:
            token = self.rt.auth.issue_reset_token(target["id"], by=row["id"], reason="admin")
        except AuthError:
            raise AdminError("conta_indisponivel", "A conta está suspensa ou com perfil inválido.", 409) from None
        return {"token": token, "path": f"/redefinir-senha?token={token}", "expiresInMinutes": 30}

    def revoke_sessions(self, actor: Session, user_id: object) -> None:
        row = self._actor_row(actor)
        target = self._target(row, user_id)
        self.rt.auth.logout_all(target["id"], by=row["id"])

    def _active_superadmins(self) -> int:
        return self.rt.users.count_active_with_role(
            [k for k, v in self.rt.settings.roles.mapping.items() if v == "superadmin"])
