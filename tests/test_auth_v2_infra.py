"""Configuração, repositório PostgreSQL (SQL parametrizado, SEM conexão real), estado/Blob, senhas, papéis, eventos."""
import io
import json

import pytest

from auth_v2_support import Clock, make_settings
from backend.auth_v2 import passwords as pw
from backend.auth_v2.config import ConfigError, load_settings
from backend.auth_v2.events import LogEventSink
from backend.auth_v2.identity import StableUnitRegistry, RegistryConfig, normalize_official_id
from backend.auth_v2.repository_pg import (DatabaseUnavailable, FeatureBlocked, PostgresUnitRepository,
                                           PostgresUserRepository, WritesDisabled, normalize_unit_row)
from backend.auth_v2.roles import RoleCatalog, RoleConfigError, normalize_role_value
from backend.auth_v2.state import (AuditStore, BlobBackend, LocalFileBackend, MemoryBackend, StateSecurityStore,
                                   StateUnavailable)

ENV_OK = {"AUTH_V2_ENABLED": "true", "AUTH_V2_SIGNING_KEY": "k" * 40, "AUTH_V2_DB_HOST": "db.invalid",
          "AUTH_V2_DB_NAME": "n", "AUTH_V2_DB_USER": "u", "AUTH_V2_DB_PASSWORD": "p"}


# ------------------------------------------------------------------ configuração
def test_flag_is_off_by_default_and_nothing_else_is_read():
    s = load_settings({})
    assert s.enabled is False and s.signing_key == b"" and s.db_writes_enabled is False
    assert load_settings({"AUTH_V2_ENABLED": "false", "AUTH_V2_SIGNING_KEY": "x" * 50}).enabled is False


def test_enabled_requires_key_and_database_and_defaults_are_safe():
    s = load_settings({"AUTH_V2_ENABLED": "1"})
    assert s.startup_problems and not s.db_configured
    ok = load_settings(ENV_OK)
    assert ok.startup_problems == [] and ok.db_writes_enabled is False and ok.allow_name_match is False
    assert ok.official_id_type is None and ok.cookie_secure is True and ok.service_token_sha256 == ""


def test_short_signing_key_is_a_startup_problem():
    assert load_settings({**ENV_OK, "AUTH_V2_SIGNING_KEY": "curta"}).startup_problems


@pytest.mark.parametrize("name,value", [
    ("AUTH_V2_USERS_TABLE", 'usuarios_portal"; DROP TABLE x;--'), ("AUTH_V2_DB_SCHEMA", "dados ifood"),
    ("AUTH_V2_UNITS_TABLE", "uni-dades"), ("AUTH_V2_USERS_COLUMNS", '{"username": "u; drop"}'),
    ("AUTH_V2_USERS_COLUMNS", "nao-json"), ("AUTH_V2_OFFICIAL_ID_TYPE", "cnpj"), ("AUTH_V2_ROLE_MAP", '{"root": "deus"}'),
])
def test_hostile_or_invalid_configuration_is_rejected(name, value):
    with pytest.raises(ConfigError):
        load_settings({**ENV_OK, name: value})


def test_column_mapping_and_optional_columns():
    s = load_settings({**ENV_OK, "AUTH_V2_USERS_COLUMNS": '{"username": "login", "email": null}'})
    assert s.user_columns["username"] == "login" and "email" not in s.user_columns
    repo = PostgresUserRepository(s, connect=lambda: None)
    assert "email" not in repo.capabilities


def test_required_user_column_missing_blocks_the_repository():
    s = load_settings({**ENV_OK, "AUTH_V2_USERS_COLUMNS": '{"is_first_login": null}'})
    with pytest.raises(FeatureBlocked):
        PostgresUserRepository(s, connect=lambda: None)


# ------------------------------------------------------------------ repositório (SQL)
class FakeCursor:
    def __init__(self, conn):
        self.conn, self.description, self.rowcount = conn, None, 1

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self.conn.calls.append((sql, params))
        result = self.conn.results.pop(0) if self.conn.results else []
        cols = list(result[0].keys()) if result else ["x"]
        self.description = [(c,) for c in cols]
        self._rows = [tuple(r.values()) for r in result]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, results=None):
        self.calls, self.results, self.closed = [], list(results or []), False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


def repo_with(results, **env):
    conn = FakeConn(results)
    s = load_settings({**ENV_OK, **env})
    return PostgresUserRepository(s, connect=lambda: conn), conn


USER_ROW = {"id": 1, "username": "u", "email": "e@x.invalid", "password_hash": "$argon2id$x", "role": "admin", "is_active": True,
            "is_first_login": False, "id_unidades": [10], "nome_completo": None, "telefone": None}


def test_login_lookup_is_parameterized_even_with_injection_payloads():
    attack = "x' OR '1'='1'; DROP TABLE dados_ifood.usuarios_portal; --"
    repo, conn = repo_with([[USER_ROW]])
    assert repo.get_by_login(attack)["id"] == 1
    sql, params = conn.calls[0]
    assert attack not in sql and "DROP" not in sql and params == (attack, attack)
    assert sql.count("%s") == 2 and '"dados_ifood"."usuarios_portal"' in sql and "lower(" in sql
    assert conn.closed is True


def test_ambiguous_login_matches_return_none():
    repo, _ = repo_with([[USER_ROW, {**USER_ROW, "id": 2}]])
    assert repo.get_by_login("u") is None
    repo, _ = repo_with([[]])
    assert repo.get_by_login("nao") is None


def test_get_by_id_rejects_non_integers_without_querying():
    repo, conn = repo_with([])
    assert repo.get_by_id("1; DROP") is None and repo.get_by_id(True) is None and conn.calls == []


def test_without_email_column_login_uses_username_only():
    repo, conn = repo_with([[USER_ROW]], AUTH_V2_USERS_COLUMNS='{"email": null}')
    repo.get_by_login("u")
    assert "email" not in conn.calls[0][0] and conn.calls[0][1] == ("u",)


def test_writes_are_blocked_by_default_before_any_connection():
    called = []
    s = load_settings(ENV_OK)
    repo = PostgresUserRepository(s, connect=lambda: called.append(1) or FakeConn())
    for call in (lambda: repo.set_password(1, "h", expected_old_hash="o"), lambda: repo.create_user({"username": "a", "password_hash": "h", "role": "funcionario"}),
                 lambda: repo.update_user(1, {"is_active": False})):
        with pytest.raises(WritesDisabled):
            call()
    assert called == []


def test_password_update_is_compare_and_swap_and_clears_first_login():
    repo, conn = repo_with([[]], AUTH_V2_DB_WRITES_ENABLED="true")
    assert repo.set_password(7, "$argon2id$novo", expected_old_hash="$argon2id$velho") is True
    sql, params = conn.calls[0]
    assert sql.startswith("UPDATE") and '"is_first_login" = FALSE' in sql and 'AND "password_hash" = %s' in sql
    assert params == ("$argon2id$novo", 7, "$argon2id$velho") and "$argon2id$novo" not in sql


def test_update_whitelist_and_missing_columns():
    repo, conn = repo_with([[]], AUTH_V2_DB_WRITES_ENABLED="true")
    with pytest.raises(ValueError):
        repo.update_user(1, {"id": 99})
    with pytest.raises(ValueError):
        repo.update_user(1, {"role; DROP": "x"})
    with pytest.raises(FeatureBlocked):
        repo.update_user(1, {"permissoes": {"v": 1}})                      # coluna inexistente => bloqueado
    repo.update_user(1, {"role": "funcionario", "id_unidades": [10]})
    sql, params = conn.calls[-1]
    assert sql.count("%s") == 3 and params == ("funcionario", [10], 1) and "funcionario" not in sql


def test_jsonb_dict_values_are_wrapped_for_psycopg2_but_lists_stay_arrays():
    """Regressão: o psycopg2 levanta "can't adapt type 'dict'" para a coluna JSONB `permissoes`."""
    from psycopg2.extras import Json
    repo, conn = repo_with([[]], AUTH_V2_DB_WRITES_ENABLED="true", AUTH_V2_USERS_COLUMNS='{"permissoes": "permissoes"}')
    overrides = {"v": 1, "grant": [], "deny": ["financeiro.ver"]}
    repo.update_user(7, {"permissoes": overrides, "id_unidades": [1, 2]})
    _sql, params = conn.calls[-1]
    assert isinstance(params[0], Json) and params[0].adapted == overrides
    assert params[1] == [1, 2] and params[2] == 7
    repo, conn = repo_with([[{"id": 5}], [USER_ROW]], AUTH_V2_DB_WRITES_ENABLED="true", AUTH_V2_USERS_COLUMNS='{"permissoes": "permissoes"}')
    repo.create_user({"username": "novo", "password_hash": "h", "role": "funcionario", "permissoes": overrides})
    assert any(isinstance(v, Json) for v in conn.calls[0][1])


def test_create_user_requires_fields_and_uses_returning():
    repo, conn = repo_with([[{"id": 5}], [USER_ROW]], AUTH_V2_DB_WRITES_ENABLED="true")
    with pytest.raises(ValueError):
        repo.create_user({"username": "a"})
    out = repo.create_user({"username": "novo", "password_hash": "h", "role": "funcionario", "id_unidades": [10]})
    assert out["id"] == 1 and "RETURNING" in conn.calls[0][0] and "novo" not in conn.calls[0][0]


def test_database_down_never_leaks_connection_details():
    import backend.auth_v2.repository_pg as mod
    repo = PostgresUserRepository(load_settings(ENV_OK), connect=lambda: (_ for _ in ()).throw(DatabaseUnavailable("OperationalError")))
    with pytest.raises(DatabaseUnavailable) as exc:
        repo.get_by_id(1)
    assert "db.invalid" not in str(exc.value) and "p" != str(exc.value)


def test_unit_row_normalization_fails_closed():
    s = load_settings({**ENV_OK, "AUTH_V2_OFFICIAL_ID_TYPE": "restaurant_id"})
    raw = {"id": 1, "nome_operacional": "L", "marca": "ital", "ativa": True, "identidade_status": "Confirmada", "restaurant_id": 77, "uuid": None, "merchant_id": None}
    assert normalize_unit_row(raw, s)["identidade_status"] == "confirmada"
    assert normalize_unit_row({**raw, "identidade_status": "pendente"}, s)["identidade_status"] == "nao_confirmada"
    assert normalize_unit_row({**raw, "identidade_status": True}, s)["identidade_status"] == "confirmada"
    assert normalize_unit_row({**raw, "identidade_status": 1}, s)["identidade_status"] == "nao_confirmada"
    no_col = load_settings({**ENV_OK, "AUTH_V2_OFFICIAL_ID_TYPE": "restaurant_id", "AUTH_V2_UNITS_COLUMNS": '{"identidade_status": null}'})
    assert normalize_unit_row(raw, no_col)["identidade_status"] == "nao_confirmada"
    assert normalize_unit_row(raw, load_settings(ENV_OK))["id_oficial_tipo"] is None
    reg = StableUnitRegistry([normalize_unit_row(raw, load_settings(ENV_OK))], RegistryConfig(official_type=None))
    assert reg.ready is False and reg.valid_ids == frozenset()


def test_unit_repository_reads_only():
    conn = FakeConn([[{"id": 1, "nome_operacional": "L", "marca": "m", "ativa": True, "identidade_status": "confirmada", "restaurant_id": 1, "uuid": None, "merchant_id": None}]])
    repo = PostgresUnitRepository(load_settings({**ENV_OK, "AUTH_V2_OFFICIAL_ID_TYPE": "restaurant_id"}), connect=lambda: conn)
    rows = repo.list_units()
    assert rows[0]["id_oficial"] == 1 and conn.calls[0][0].startswith("SELECT") and "UPDATE" not in conn.calls[0][0]


def test_identifier_normalization():
    assert normalize_official_id("restaurant_id", 1001) == "1001" and normalize_official_id("restaurant_id", True) is None
    assert normalize_official_id("uuid", "ABCDEF12-3456-7890-ABCD-EF1234567890") == "abcdef12-3456-7890-abcd-ef1234567890"
    assert normalize_official_id("uuid", "nao-uuid") is None and normalize_official_id("merchant_id", "a b") is None
    assert normalize_official_id("cnpj", "1") is None


# ------------------------------------------------------------------ estado (Blob/arquivo)
def test_security_store_failure_window_lock_and_clear():
    clock = Clock()
    store = StateSecurityStore(MemoryBackend(), "t", clock=clock, cache_ttl=0)
    for i in range(3):
        assert store.add_failure("acct:x", clock.now + i, 900) == i + 1
    assert store.failures("acct:x", clock.now + 3, 900) == 3 and store.failures("acct:x", clock.now + 2000, 900) == 0
    store.lock("acct:x", clock.now + 100)
    assert store.locked_until("acct:x") == clock.now + 100
    store.clear("acct:x")
    assert store.locked_until("acct:x") == 0 and store.failures("acct:x", clock.now, 900) == 0


def test_security_store_session_revocation_and_reset_markers():
    clock = Clock()
    store = StateSecurityStore(MemoryBackend(), "t", clock=clock, cache_ttl=0)
    store.revoke_sid(5, "sid1", clock.now + 100)
    assert store.is_sid_revoked(5, "sid1", clock.now) and not store.is_sid_revoked(5, "sid1", clock.now + 200)
    assert not store.is_sid_revoked(6, "sid1", clock.now)
    store.set_valid_after(5, 123.0)
    store.set_reset_not_before(5, 456.0)
    assert store.valid_after(5) == 123.0 and store.reset_not_before(5) == 456.0 and store.valid_after(6) == 0.0


def test_state_keys_do_not_contain_usernames_or_ips():
    backend = MemoryBackend()
    store = StateSecurityStore(backend, "t", cache_ttl=0)
    store.add_failure("acct:matheus_leme", 1.0, 900)
    store.add_failure("ip:203.0.113.9", 1.0, 900)
    assert not any("matheus" in p or "203.0" in p for p in backend.docs)
    assert all("matheus" not in json.dumps(d) for d in backend.docs.values())


def test_state_unavailable_fails_closed_through_the_store():
    backend = MemoryBackend()
    store = StateSecurityStore(backend, "t", cache_ttl=0)
    backend.fail = True
    with pytest.raises(StateUnavailable):
        store.valid_after(1)
    with pytest.raises(StateUnavailable):
        store.add_failure("k", 1.0, 10)


def test_security_store_cache_is_short_lived():
    clock = Clock()
    backend = MemoryBackend()
    store = StateSecurityStore(backend, "t", clock=clock, cache_ttl=3.0)
    store.set_valid_after(5, 10.0)
    backend.docs["t/user/5"]["valid_after"] = 99.0                          # outra instância escreveu
    assert store.valid_after(5) == 10.0
    clock.advance(4)
    assert store.valid_after(5) == 99.0


def test_local_file_backend_roundtrip_and_path_safety(tmp_path):
    b = LocalFileBackend(tmp_path)
    b.write("auth/x", {"a": 1})
    assert b.read("auth/x") == {"a": 1} and b.read("auth/nao") is None
    b.write("../../fora", {"a": 2})
    assert not (tmp_path.parent / "fora.json").exists()


class FakeBlobClient:
    def __init__(self, store, fail=False):
        self.store, self.fail, self.puts = store, fail, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, path, **kw):
        assert kw["access"] == "private" and kw["use_cache"] is False
        if self.fail:
            raise RuntimeError("rede")
        if path not in self.store:
            from vercel.blob import BlobNotFoundError
            raise BlobNotFoundError()
        return type("R", (), {"content": self.store[path], "status_code": 200})()

    def put(self, path, body, **kw):
        assert kw["access"] == "private" and kw["overwrite"] is True and kw["cache_control_max_age"] == 0
        self.store[path] = body


def test_blob_backend_is_private_uncached_and_maps_errors():
    store = {}
    b = BlobBackend("tok", client_factory=lambda: FakeBlobClient(store))
    assert b.read("p") is None
    b.write("p", {"x": 1})
    assert b.read("p") == {"x": 1}
    bad = BlobBackend("tok", client_factory=lambda: FakeBlobClient(store, fail=True))
    with pytest.raises(StateUnavailable) as exc:
        bad.read("p")
    assert "tok" not in str(exc.value)


def test_audit_store_keeps_recent_events_only_and_orders_newest_first():
    clock = Clock()
    audit = AuditStore(MemoryBackend(), "t", clock=clock, max_events=3)
    for i in range(5):
        audit.append({"type": "x", "n": i})
        clock.advance(1)
    assert [e["n"] for e in audit.recent()] == [4, 3, 2]


# ------------------------------------------------------------------ eventos / senhas / papéis
def test_log_sink_refuses_secret_like_fields_and_prints_json_without_secrets():
    out = io.StringIO()
    sink = LogEventSink(stream=out, clock=lambda: 1.0)
    sink.emit("login_ok", user_id=1, papel="administrador")
    with pytest.raises(ValueError):
        sink.emit("x", password_hash="abc")
    with pytest.raises(ValueError):
        sink.emit("x", reset_token="abc")
    line = json.loads(out.getvalue().strip())
    assert line["event"] == "auth_v2.login_ok" and line["user_id"] == 1


def test_password_hashing_and_verification_rules():
    h = pw.hash_password("Senha-Forte-123!", fast_for_tests=True)
    assert h.startswith("$argon2id$") and pw.verify_password("Senha-Forte-123!", h).ok and not pw.verify_password("errada", h).ok
    prod = pw.hash_password("Senha-Forte-123!")
    assert "m=65536,t=3,p=4" in prod and pw.verify_password("Senha-Forte-123!", prod).needs_rehash is False
    for bad in (None, "", "texto-qualquer", "a" * 64, "$argon2id$quebrado"):
        with pytest.raises(pw.UnsupportedHashFormat):
            pw.verify_password("x", bad)
    import base64, hashlib
    dk = hashlib.pbkdf2_hmac("sha256", b"abc", b"salt", 1000)
    assert pw.verify_password("abc", f"pbkdf2_sha256$1000$salt${base64.b64encode(dk).decode()}").ok


def test_password_policy():
    assert pw.validate_new_password("Uma-Senha-Boa-2026", username="joao", email="j@x.invalid") == []
    assert pw.validate_new_password("curta1!")
    assert pw.validate_new_password("joao-senha-1234", username="joao")
    assert pw.validate_new_password("x" * 200)
    assert pw.validate_new_password("somenteletrasaquiok")


def test_role_catalog_rules():
    c = RoleCatalog()
    assert c.canonical("admin") == "administrador" and c.canonical("ADMIN") == "administrador"
    assert c.canonical(" Superadmin ") == "superadmin" and c.canonical("superadmin") == "superadmin"
    assert c.resolve("ADMIN").needs_data_fix and not c.resolve("admin").needs_data_fix
    for hostile in (None, 1, "", "admin\x00", "admın", "super admin", "root", "a" * 40, ["admin"], "admin1"):
        assert c.canonical(hostile) is None
    with pytest.raises(RoleConfigError):
        RoleCatalog({"Admin": "administrador"})
    with pytest.raises(RoleConfigError):
        RoleCatalog({"x": "deus"})
    assert normalize_role_value("  FrAnQuEaDo ") == "franqueado"
