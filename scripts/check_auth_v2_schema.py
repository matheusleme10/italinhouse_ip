#!/usr/bin/env python3
"""Verificação SOMENTE LEITURA do esquema usado pelo login individual (AUTH_V2_*).

Consulta apenas `information_schema.columns` (nomes/tipos de colunas — nenhum dado de usuário, nenhum hash).
Abre a transação como READ ONLY. Não executa DDL/DML. Quem decide rodar contra o banco real é o Matheus:

    python scripts/check_auth_v2_schema.py --connect            # usa as mesmas AUTH_V2_DB_* do backend
    python scripts/check_auth_v2_schema.py --from-json cols.json  # offline: {"usuarios_portal": {"coluna": "tipo"}, "unidades": {...}}

Saída: o que está OK, o que está ausente e qual recurso fica bloqueado. Código de saída 0 = apto, 1 = bloqueios.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.auth_v2.config import OPTIONAL_USER_COLUMNS, AuthV2Settings, load_settings  # noqa: E402

# lógica -> (tipos aceitáveis (prefixos de data_type/udt_name), recurso bloqueado se faltar/for incompatível)
USER_REQUIREMENTS = {
    "id": (("int", "bigint", "smallint"), "login"),
    "username": (("text", "character", "varchar"), "login"),
    "password_hash": (("text", "character", "varchar"), "login"),
    "role": (("text", "character", "varchar"), "login"),
    "is_active": (("bool",), "login"),
    "is_first_login": (("bool",), "primeiro acesso"),
    "id_unidades": (("array", "_int", "int4[]"), "autorização por loja"),
    "email": (("text", "character", "varchar"), "login por e-mail e 'Esqueci minha senha'"),
    "nome_completo": (("text", "character", "varchar"), "exibição do nome"),
    "telefone": (("text", "character", "varchar"), "contato"),
    "permissoes": (("json", "jsonb", "text"), "permissões individuais por funcionalidade"),
}
UNIT_REQUIREMENTS = {
    "id": (("int", "bigint", "smallint"), "autorização por loja"),
    "nome_operacional": (("text", "character", "varchar"), "autorização por loja"),
    "ativa": (("bool",), "autorização por loja"),
    "identidade_status": (("text", "character", "varchar"), "autorização por loja"),
    "marca": (("text", "character", "varchar"), "exibição da marca (opcional)"),
    "restaurant_id": (("text", "character", "varchar", "int", "bigint"), "ID oficial restaurant_id"),
    "uuid": (("uuid", "text", "character", "varchar"), "ID oficial uuid"),
    "merchant_id": (("text", "character", "varchar", "int", "bigint"), "ID oficial merchant_id"),
}
SOFT_UNIT = {"marca"}


def _type_ok(actual: str, accepted: tuple[str, ...]) -> bool:
    a = str(actual).lower()
    return any(a.startswith(t) or t in a for t in accepted)


def check_schema(settings: AuthV2Settings, columns: dict[str, dict[str, str]]) -> dict:
    """`columns`: {tabela: {coluna: tipo}}. Função pura (testável sem banco)."""
    report = {"ok": [], "blocked": [], "warnings": []}
    for table, mapping, req, soft in (
        (settings.users_table, settings.user_columns, USER_REQUIREMENTS, set(OPTIONAL_USER_COLUMNS)),
        (settings.units_table, settings.unit_columns, UNIT_REQUIREMENTS, SOFT_UNIT),
    ):
        actual = {k.lower(): v for k, v in (columns.get(table) or {}).items()}
        if not actual:
            report["blocked"].append(f"{settings.schema}.{table}: tabela não encontrada ou sem permissão de leitura do catálogo")
            continue
        for logical, (types, feature) in req.items():
            if logical in ("restaurant_id", "uuid", "merchant_id") and logical != settings.official_id_type:
                continue                                                    # só o tipo oficial escolhido é exigido
            col = mapping.get(logical)
            if col is None:
                msg = f"{table}.{logical}: não mapeada -> bloqueia {feature}"
            elif col.lower() not in actual:
                msg = f"{table}.{col}: ausente -> bloqueia {feature}"
            elif not _type_ok(actual[col.lower()], types):
                msg = f"{table}.{col}: tipo '{actual[col.lower()]}' inesperado -> revisar ({feature})"
            else:
                report["ok"].append(f"{table}.{col} ({actual[col.lower()]})")
                continue
            (report["warnings"] if logical in soft else report["blocked"]).append(msg)
    if not settings.official_id_type:
        report["blocked"].append("AUTH_V2_OFFICIAL_ID_TYPE não definido -> nenhum acesso restrito por loja (falha fechada)")
    if not settings.db_writes_enabled:
        report["warnings"].append("AUTH_V2_DB_WRITES_ENABLED desligado -> troca de senha e gestão de usuários ficam bloqueadas (503)")
    return report


def fetch_columns(settings: AuthV2Settings) -> dict[str, dict[str, str]]:
    from backend.auth_v2.repository_pg import make_connect
    conn = make_connect(settings)()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = %s AND table_name = ANY(%s)",
                    (settings.schema, [settings.users_table, settings.units_table]))
        out: dict[str, dict[str, str]] = {}
        for table, column, dtype in cur.fetchall():
            out.setdefault(table, {})[column] = dtype
        return out
    finally:
        conn.rollback()
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--connect", action="store_true", help="lê information_schema no banco configurado (somente leitura)")
    ap.add_argument("--from-json", help="arquivo JSON {tabela: {coluna: tipo}} (modo offline)")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    env["AUTH_V2_ENABLED"] = "1"
    settings = load_settings(env)
    if args.from_json:
        columns = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
    elif args.connect:
        columns = fetch_columns(settings)
    else:
        ap.error("informe --connect ou --from-json")
    report = check_schema(settings, columns)
    for key, title in (("ok", "OK"), ("warnings", "AVISOS"), ("blocked", "BLOQUEIOS")):
        print(f"[{title}]")
        for line in report[key]:
            print(f"  - {line}")
    return 1 if report["blocked"] else 0


if __name__ == "__main__":
    sys.exit(main())
