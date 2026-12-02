"""Normalização segura e lista explícita de papéis.

O valor de `usuarios_portal.role` NUNCA é comparado diretamente na autorização: passa por `RoleCatalog`, que
devolve um papel CANÔNICO ou None. Normalização mínima (ASCII, ≤32, minúsculas); valor fora da lista explícita
=> sem permissões e sem login. `admin`/`ADMIN` => `administrador` (nunca `superadmin`); `superadmin` só vale
quando o valor `superadmin` existe no banco.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Mapping

CANONICAL_ROLES: tuple[str, ...] = (
    "superadmin", "administrador", "gestor_rede", "franqueado", "gerente_loja", "funcionario",
)
RANK: dict[str, int] = {r: i * 10 for i, r in enumerate(CANONICAL_ROLES)}
NETWORK_ROLES = frozenset({"superadmin", "administrador", "gestor_rede"})
ADMIN_ROLES = frozenset({"superadmin", "administrador"})

DEFAULT_ROLE_MAP: dict[str, str] = {
    "superadmin": "superadmin",
    "admin": "administrador",
    "administrador": "administrador",
    "gestor_rede": "gestor_rede",
    "franqueado": "franqueado",
    "gerente_loja": "gerente_loja",
    "gerente": "gerente_loja",
    "funcionario": "funcionario",
}

_RAW_ROLE_RE = re.compile(r"^[A-Za-z_-]{1,32}$")


class RoleConfigError(ValueError):
    """Configuração inválida do mapa de papéis (o v2 não deve ligar)."""


def normalize_role_value(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not _RAW_ROLE_RE.fullmatch(text):
        return None
    return text.lower()


@dataclass(frozen=True)
class RoleResolution:
    raw: object
    key: str | None
    canonical: str | None
    status: str                # 'ok' | 'normalizado' | 'desconhecido' | 'invalido'

    @property
    def usable(self) -> bool:
        return self.canonical is not None

    @property
    def needs_data_fix(self) -> bool:
        return self.status == "normalizado"


class RoleCatalog:
    def __init__(self, mapping: Mapping[str, str] | None = None):
        source = DEFAULT_ROLE_MAP if mapping is None else mapping
        clean: dict[str, str] = {}
        for key, target in source.items():
            nkey = normalize_role_value(key)
            if nkey is None or nkey != key:
                raise RoleConfigError(f"chave de papel inválida/não normalizada: {key!r}")
            if target not in CANONICAL_ROLES:
                raise RoleConfigError(f"papel canônico desconhecido: {target!r}")
            clean[nkey] = target
        self._map = clean

    @classmethod
    def from_json(cls, text: str | None) -> "RoleCatalog":
        if not text:
            return cls()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RoleConfigError("AUTH_V2_ROLE_MAP não é JSON válido") from exc
        if not isinstance(data, dict) or not data:
            raise RoleConfigError("AUTH_V2_ROLE_MAP deve ser um objeto não vazio")
        return cls(data)

    @property
    def mapping(self) -> dict[str, str]:
        return dict(self._map)

    def db_value_for(self, canonical: str) -> str:
        """Valor a gravar em `role` ao criar/alterar usuários (o canônico, que existe no mapa)."""
        if canonical not in CANONICAL_ROLES:
            raise RoleConfigError(f"papel desconhecido: {canonical!r}")
        return canonical

    def resolve(self, raw: object) -> RoleResolution:
        key = normalize_role_value(raw)
        if key is None:
            return RoleResolution(raw, None, None, "invalido")
        canonical = self._map.get(key)
        if canonical is None:
            return RoleResolution(raw, key, None, "desconhecido")
        return RoleResolution(raw, key, canonical, "ok" if raw == key else "normalizado")

    def canonical(self, raw: object) -> str | None:
        return self.resolve(raw).canonical
