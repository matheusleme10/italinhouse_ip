"""Configuração do v2 (somente variáveis de ambiente; nenhum valor padrão sensível; nenhum segredo no código).

Nomes (valores NUNCA versionados): ver `.env.local.example`.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Mapping

from .roles import RoleCatalog, RoleConfigError

_TRUE = {"1", "true", "yes", "on", "sim"}
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

DEFAULT_USER_COLUMNS: dict[str, str] = {
    "id": "id", "username": "username", "email": "email", "password_hash": "password_hash",
    "role": "role", "is_active": "is_active", "is_first_login": "is_first_login",
    "id_unidades": "id_unidades", "nome_completo": "nome_completo", "telefone": "telefone",
}
# Colunas opcionais: se não existirem na tabela real, o recurso correspondente fica BLOQUEADO (nunca improvisado).
OPTIONAL_USER_COLUMNS = ("email", "nome_completo", "telefone", "permissoes")

DEFAULT_UNIT_COLUMNS: dict[str, str] = {
    "id": "id", "nome_operacional": "nome_operacional", "marca": "marca", "ativa": "ativa",
    "identidade_status": "identidade_status",
    "restaurant_id": "restaurant_id", "uuid": "uuid", "merchant_id": "merchant_id",
}


class ConfigError(ValueError):
    pass


def _flag(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = str(env.get(name, "")).strip().lower()
    return default if not raw else raw in _TRUE


def _ident(value: str, what: str) -> str:
    v = str(value).strip().lower()
    if not _IDENT.fullmatch(v):
        raise ConfigError(f"identificador SQL inválido para {what}")
    return v


def _columns(env: Mapping[str, str], name: str, defaults: Mapping[str, str]) -> dict[str, str]:
    raw = str(env.get(name, "")).strip()
    cols = dict(defaults)
    if raw:
        try:
            override = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{name} não é JSON válido") from exc
        if not isinstance(override, dict):
            raise ConfigError(f"{name} deve ser um objeto")
        for logical, actual in override.items():
            if actual is None:
                cols.pop(str(logical), None)              # coluna inexistente: recurso bloqueado
            else:
                cols[str(logical)] = actual
    return {k: _ident(v, f"{name}.{k}") for k, v in cols.items()}


@dataclass(frozen=True)
class AuthV2Settings:
    enabled: bool = False
    signing_key: bytes = b""
    db: Mapping[str, str] = field(default_factory=dict)       # host/port/name/user/password/sslmode (nunca logar)
    schema: str = "dados_ifood"
    users_table: str = "usuarios_portal"
    units_table: str = "unidades"
    user_columns: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_USER_COLUMNS))
    unit_columns: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_UNIT_COLUMNS))
    db_writes_enabled: bool = False
    roles: RoleCatalog = field(default_factory=RoleCatalog)
    official_id_type: str | None = None
    allow_name_match: bool = False
    service_token_sha256: str = ""
    public_url: str = ""
    cookie_secure: bool = True
    state_prefix: str = "ital-dashboard/auth-v2"

    @property
    def db_configured(self) -> bool:
        d = self.db
        return bool(d.get("url") or (d.get("host") and d.get("name") and d.get("user") and d.get("password")))

    @property
    def startup_problems(self) -> list[str]:
        problems = []
        if len(self.signing_key) < 32:
            problems.append("AUTH_V2_SIGNING_KEY ausente ou curta (mín. 32 caracteres)")
        if not self.db_configured:
            problems.append("conexão PostgreSQL do v2 não configurada (AUTH_V2_DB_*)")
        return problems


def load_settings(env: Mapping[str, str] | None = None) -> AuthV2Settings:
    env = os.environ if env is None else env
    enabled = _flag(env, "AUTH_V2_ENABLED")
    if not enabled:
        return AuthV2Settings(enabled=False)
    try:
        roles = RoleCatalog.from_json(str(env.get("AUTH_V2_ROLE_MAP", "")).strip() or None)
    except RoleConfigError as exc:
        raise ConfigError(str(exc)) from exc
    official = str(env.get("AUTH_V2_OFFICIAL_ID_TYPE", "")).strip().lower() or None
    if official not in (None, "restaurant_id", "uuid", "merchant_id"):
        raise ConfigError("AUTH_V2_OFFICIAL_ID_TYPE deve ser restaurant_id, uuid ou merchant_id")
    db = {
        "url": str(env.get("AUTH_V2_DATABASE_URL", "")).strip(),
        "host": str(env.get("AUTH_V2_DB_HOST", "")).strip(),
        "port": str(env.get("AUTH_V2_DB_PORT", "5432")).strip() or "5432",
        "name": str(env.get("AUTH_V2_DB_NAME", "")).strip(),
        "user": str(env.get("AUTH_V2_DB_USER", "")).strip(),
        "password": str(env.get("AUTH_V2_DB_PASSWORD", "")),
        "sslmode": str(env.get("AUTH_V2_DB_SSLMODE", "")).strip(),
    }
    return AuthV2Settings(
        enabled=True,
        signing_key=str(env.get("AUTH_V2_SIGNING_KEY", "")).strip().encode("utf-8"),
        db=db,
        schema=_ident(env.get("AUTH_V2_DB_SCHEMA", "dados_ifood"), "AUTH_V2_DB_SCHEMA"),
        users_table=_ident(env.get("AUTH_V2_USERS_TABLE", "usuarios_portal"), "AUTH_V2_USERS_TABLE"),
        units_table=_ident(env.get("AUTH_V2_UNITS_TABLE", "unidades"), "AUTH_V2_UNITS_TABLE"),
        user_columns=_columns(env, "AUTH_V2_USERS_COLUMNS", DEFAULT_USER_COLUMNS),
        unit_columns=_columns(env, "AUTH_V2_UNITS_COLUMNS", DEFAULT_UNIT_COLUMNS),
        db_writes_enabled=_flag(env, "AUTH_V2_DB_WRITES_ENABLED"),
        roles=roles,
        official_id_type=official,
        allow_name_match=_flag(env, "AUTH_V2_ALLOW_NAME_MATCH"),
        service_token_sha256=str(env.get("AUTH_V2_SERVICE_TOKEN_SHA256", "")).strip().lower(),
        public_url=(str(env.get("AUTH_V2_PUBLIC_URL", "")).strip() or str(env.get("DASHBOARD_PUBLIC_URL", "")).strip()).rstrip("/"),
        cookie_secure=_flag(env, "AUTH_V2_COOKIE_INSECURE", False) is False,
    )
