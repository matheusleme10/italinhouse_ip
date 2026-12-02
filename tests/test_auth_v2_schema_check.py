"""Verificador de esquema (somente leitura): lógica pura, sem banco."""
import json
import sys
from pathlib import Path

import pytest

from auth_v2_support import make_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_auth_v2_schema as chk  # noqa: E402

USERS = {"id": "integer", "username": "text", "email": "text", "password_hash": "text", "role": "text",
         "is_active": "boolean", "is_first_login": "boolean", "id_unidades": "ARRAY", "nome_completo": "text", "telefone": "text"}
UNITS = {"id": "integer", "nome_operacional": "text", "marca": "text", "ativa": "boolean",
         "identidade_status": "text", "restaurant_id": "text"}


def cols(**over):
    return {"usuarios_portal": {**USERS, **over.get("u", {})}, "unidades": {**UNITS, **over.get("n", {})}}


def test_complete_schema_has_no_blockers():
    rep = chk.check_schema(make_settings(db_writes_enabled=True), cols())
    assert rep["blocked"] == [] and rep["ok"]


def test_missing_required_column_blocks_and_missing_permissoes_is_only_a_warning():
    users = {k: v for k, v in USERS.items() if k != "id_unidades"}
    rep = chk.check_schema(make_settings(), cols(u={}) | {"usuarios_portal": users})
    assert any("id_unidades" in b for b in rep["blocked"])
    rep2 = chk.check_schema(make_settings(), cols())
    assert not any("permissoes" in b for b in rep2["blocked"])
    assert any("DB_WRITES" in w for w in rep2["warnings"])


def test_unconfirmed_official_id_type_and_missing_table_block():
    rep = chk.check_schema(make_settings(official_id_type=None), {"usuarios_portal": USERS})
    text = " ".join(rep["blocked"])
    assert "OFFICIAL_ID_TYPE" in text and "unidades" in text


def test_cli_offline_mode_and_no_secret_in_output(tmp_path, capsys, monkeypatch):
    f = tmp_path / "cols.json"
    f.write_text(json.dumps(cols()), encoding="utf-8")
    monkeypatch.setenv("AUTH_V2_SIGNING_KEY", "x" * 40)
    monkeypatch.setenv("AUTH_V2_OFFICIAL_ID_TYPE", "restaurant_id")
    monkeypatch.setenv("AUTH_V2_DATABASE_URL", "postgresql://u:SEGREDO@h/db")
    assert chk.main(["--from-json", str(f)]) in (0, 1)
    assert "SEGREDO" not in capsys.readouterr().out


def test_only_reads_catalog_and_declares_read_only_transaction():
    src = Path(chk.__file__).read_text(encoding="utf-8").lower()
    assert "set transaction read only" in src
    for forbidden in ("insert ", "update ", "delete from", "alter table", "create table", "drop "):
        assert forbidden not in src.replace('"""', "").split("def fetch_columns")[1].split("def main")[0]
