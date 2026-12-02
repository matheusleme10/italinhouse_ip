"""Repositórios PostgreSQL (`dados_ifood.usuarios_portal` e `dados_ifood.unidades`).

* SOMENTE consultas parametrizadas: valores sempre via `%s`; identificadores (schema/tabela/coluna) vêm de
  configuração validada (`[a-z_][a-z0-9_]*`) e são citados — nunca de entrada do usuário.
* O DDL NÃO é conhecido com certeza: nomes de colunas vêm de um mapeamento (`config.py`). Coluna lógica
  ausente => recurso correspondente BLOQUEADO (nunca improvisado).
* ESCRITAS exigem `AUTH_V2_DB_WRITES_ENABLED=true` (o responsável pelo banco autoriza). Sem isso, qualquer
  escrita levanta `WritesDisabled` e nada é enviado ao banco.
* Este módulo nunca executa DDL.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from .config import AuthV2Settings, OPTIONAL_USER_COLUMNS
from .identity import OFFICIAL_TYPES

CONFIRMED_TEXT = {"confirmada", "confirmado", "confirmed"}


class WritesDisabled(RuntimeError):
    """Escrita no PostgreSQL ainda não autorizada pelo responsável (AUTH_V2_DB_WRITES_ENABLED)."""


class FeatureBlocked(RuntimeError):
    """Recurso depende de coluna/estrutura inexistente (precisa de decisão do responsável do banco)."""


class DatabaseUnavailable(RuntimeError):
    pass


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _db_value(value: Any) -> Any:
    """O psycopg2 não adapta `dict` sozinho (coluna JSONB `permissoes`): embrulha em `Json`.
    Listas continuam seguindo como ARRAY (`id_unidades`); os demais valores passam inalterados."""
    if isinstance(value, dict):
        from psycopg2.extras import Json
        return Json(value)
    return value


def make_connect(settings: AuthV2Settings) -> Callable[[], Any]:
    """Fábrica de conexões (psycopg2 importado só aqui; nada conecta na importação)."""
    def connect():
        import psycopg2
        d = settings.db
        common = {"connect_timeout": 5, "options": "-c statement_timeout=8000 -c idle_in_transaction_session_timeout=8000",
                  "application_name": "portal-auth-v2"}
        try:
            if d.get("url"):
                return psycopg2.connect(d["url"], **common)
            kwargs = dict(host=d["host"], port=d.get("port") or 5432, dbname=d["name"], user=d["user"],
                          password=d["password"], **common)
            if d.get("sslmode"):
                kwargs["sslmode"] = d["sslmode"]
            return psycopg2.connect(**kwargs)
        except psycopg2.Error as exc:                      # nunca propaga a mensagem (pode conter host/usuário)
            raise DatabaseUnavailable(type(exc).__name__) from None
    return connect


class _Base:
    def __init__(self, settings: AuthV2Settings, connect: Callable[[], Any] | None = None):
        self.s = settings
        self._connect = connect or make_connect(settings)

    def _run(self, sql: str, params: tuple = (), *, fetch: str = "none", write: bool = False):
        conn = self._connect()
        try:
            with conn:                                       # commit/rollback
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    if fetch == "all":
                        cols = [c[0] for c in cur.description]
                        return [dict(zip(cols, row)) for row in cur.fetchall()]
                    if fetch == "one":
                        row = cur.fetchone()
                        if row is None:
                            return None
                        return dict(zip([c[0] for c in cur.description], row))
                    return cur.rowcount
        finally:
            conn.close()


class PostgresUserRepository(_Base):
    writes_enabled: bool

    def __init__(self, settings: AuthV2Settings, connect: Callable[[], Any] | None = None):
        super().__init__(settings, connect)
        self.writes_enabled = settings.db_writes_enabled
        self.cols = dict(settings.user_columns)
        self.capabilities = frozenset(c for c in OPTIONAL_USER_COLUMNS if c in self.cols)
        for required in ("id", "username", "password_hash", "role", "is_active", "is_first_login", "id_unidades"):
            if required not in self.cols:
                raise FeatureBlocked(f"coluna obrigatória não mapeada: {required}")
        self._table = f"{_q(settings.schema)}.{_q(settings.users_table)}"

    # ---------------------------------------------------------------- leitura
    def _select(self) -> str:
        fields = ", ".join(f"{_q(actual)} AS {_q(logical)}" for logical, actual in self.cols.items())
        return f"SELECT {fields} FROM {self._table}"

    @staticmethod
    def _shape(row: dict | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        units = out.get("id_unidades")
        out["id_unidades"] = list(units) if isinstance(units, (list, tuple)) else []
        return out

    def get_by_login(self, identifier: str) -> dict | None:
        c = self.cols
        if "email" in c:
            where = f"WHERE lower({_q(c['username'])}) = lower(%s) OR lower({_q(c['email'])}) = lower(%s) LIMIT 2"
            params: tuple = (identifier, identifier)
        else:
            where = f"WHERE lower({_q(c['username'])}) = lower(%s) LIMIT 2"
            params = (identifier,)
        rows = self._run(f"{self._select()} {where}", params, fetch="all")
        if len(rows) != 1:                                   # 0 = inexistente; 2 = ambíguo (nunca adivinha)
            return None
        return self._shape(rows[0])

    def get_by_id(self, user_id: int) -> dict | None:
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            return None
        return self._shape(self._run(f"{self._select()} WHERE {_q(self.cols['id'])} = %s", (user_id,), fetch="one"))

    def list_users(self) -> list[dict]:
        rows = self._run(f"{self._select()} ORDER BY {_q(self.cols['username'])}", (), fetch="all")
        return [self._shape(r) for r in rows]

    def count_active_with_role(self, role_values: list[str]) -> int:
        c = self.cols
        row = self._run(
            f"SELECT count(*) AS n FROM {self._table} WHERE {_q(c['is_active'])} IS TRUE AND "
            f"lower({_q(c['role'])}) = ANY(%s)", ([v.lower() for v in role_values],), fetch="one")
        return int(row["n"]) if row else 0

    # ---------------------------------------------------------------- escrita (exige autorização)
    def _need_writes(self) -> None:
        if not self.writes_enabled:
            raise WritesDisabled("escritas no PostgreSQL não autorizadas")

    def set_password(self, user_id: int, new_hash: str, *, expected_old_hash: str | None) -> bool:
        self._need_writes()
        c = self.cols
        sql = (f"UPDATE {self._table} SET {_q(c['password_hash'])} = %s, {_q(c['is_first_login'])} = FALSE "
               f"WHERE {_q(c['id'])} = %s")
        params: list[Any] = [new_hash, user_id]
        if expected_old_hash is not None:                    # comparar-e-trocar (uso único do link)
            sql += f" AND {_q(c['password_hash'])} = %s"
            params.append(expected_old_hash)
        return bool(self._run(sql, tuple(params), write=True))

    _WRITABLE = ("username", "email", "role", "is_active", "is_first_login", "id_unidades", "nome_completo",
                 "telefone", "permissoes", "password_hash")

    def create_user(self, fields: dict) -> dict:
        self._need_writes()
        data = self._writable(fields)
        for required in ("username", "password_hash", "role"):
            if required not in data:
                raise ValueError(f"campo obrigatório: {required}")
        data.setdefault("is_active", True)
        data.setdefault("is_first_login", True)
        data.setdefault("id_unidades", [])
        names = [_q(self.cols[k]) for k in data]
        sql = (f"INSERT INTO {self._table} ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(data))}) "
               f"RETURNING {_q(self.cols['id'])} AS id")
        row = self._run(sql, tuple(_db_value(v) for v in data.values()), fetch="one")
        return self.get_by_id(row["id"]) or {}

    def update_user(self, user_id: int, fields: dict) -> bool:
        self._need_writes()
        data = self._writable(fields)
        if not data:
            return False
        sets = ", ".join(f"{_q(self.cols[k])} = %s" for k in data)
        sql = f"UPDATE {self._table} SET {sets} WHERE {_q(self.cols['id'])} = %s"
        return bool(self._run(sql, (*(_db_value(v) for v in data.values()), user_id), write=True))

    def _writable(self, fields: Mapping[str, Any]) -> dict:
        out: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in self._WRITABLE:
                raise ValueError(f"campo não gravável: {key}")
            if key not in self.cols:
                raise FeatureBlocked(f"coluna inexistente/não mapeada: {key}")
            out[key] = value
        return out


def normalize_unit_row(raw: Mapping[str, Any], settings: AuthV2Settings) -> dict:
    """Linha de `unidades` (colunas lógicas) -> formato do `StableUnitRegistry`. Falha fechada:
    sem tipo oficial configurado ou sem coluna de confirmação => identidade NÃO confirmada."""
    off = settings.official_id_type
    status = raw.get("identidade_status")
    if "identidade_status" in settings.unit_columns:
        if isinstance(status, bool):
            confirmed = status is True
        else:
            confirmed = isinstance(status, str) and status.strip().lower() in CONFIRMED_TEXT
    else:
        confirmed = False
    out: dict[str, Any] = {
        "id": raw.get("id"),
        "nome_operacional": raw.get("nome_operacional"),
        "marca": raw.get("marca"),
        "ativa": raw.get("ativa"),
        "identidade_status": "confirmada" if confirmed else "nao_confirmada",
        "id_oficial_tipo": off,
        "id_oficial": raw.get(off) if off in OFFICIAL_TYPES else None,
        "nomes_alternativos": [],
    }
    for t in OFFICIAL_TYPES:
        out[f"{t}_observado"] = raw.get(t)
    return out


class PostgresUnitRepository(_Base):
    def __init__(self, settings: AuthV2Settings, connect: Callable[[], Any] | None = None):
        super().__init__(settings, connect)
        self.cols = dict(settings.unit_columns)
        self._table = f"{_q(settings.schema)}.{_q(settings.units_table)}"

    def list_units(self) -> list[dict]:
        fields = ", ".join(f"{_q(actual)} AS {_q(logical)}" for logical, actual in self.cols.items())
        rows = self._run(f"SELECT {fields} FROM {self._table}", (), fetch="all")
        return [normalize_unit_row(r, self.s) for r in rows]
