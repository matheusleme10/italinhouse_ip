"""Ponta a ponta HTTP (FastAPI TestClient) do login individual, com banco/Blob SUBSTITUÍDOS por memória."""
import hashlib

import pytest
from fastapi.testclient import TestClient

import backend.main as main_module
from auth_v2_support import PW, Clock, clone, make_runtime, make_users, payload_fixture
from backend.auth_v2 import runtime as v2_runtime

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def env(monkeypatch):
    clock = Clock()
    rt = make_runtime(clock=clock)
    v2_runtime.set_runtime(rt)
    payload = payload_fixture()

    async def fake_payload():
        return clone(payload)

    async def fake_summary_source():
        meta = payload["rows"][0]
        summary = {k: clone(meta[k]) for k in ("networkSummary", "networkHistory", "unitStats", "unitHistory", "dataShift")}
        return summary, {"2026-08": clone(meta["catalogCube"])}

    async def no_events(_event):
        return True

    monkeypatch.setattr(main_module, "read_current_payload", fake_payload)
    monkeypatch.setattr(main_module, "_active_summary_source", fake_summary_source)
    monkeypatch.setattr(main_module, "_record_access_event", no_events)
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")
    yield rt, TestClient(main_module.app), clock
    v2_runtime.reset()


def v2_login(client, user, password=None, headers=None):
    return client.post("/api/v2/auth/login", json={"identifier": user, "password": password or PW[user]},
                       headers={**ORIGIN, **(headers or {})})


def csrf_of(res):
    return {"x-csrf-token": res.json()["csrfToken"], **ORIGIN}


# ------------------------------------------------------------------ flag desligada
def test_feature_flag_off_by_default_keeps_legacy_login_intact(monkeypatch):
    v2_runtime.reset()
    monkeypatch.delenv("AUTH_V2_ENABLED", raising=False)
    client = TestClient(main_module.app)
    assert client.get("/api/v2/auth/config").json() == {"enabled": False, "configured": False, "legacyLogin": True}
    assert client.post("/api/v2/auth/login", json={"identifier": "a", "password": "b"}, headers=ORIGIN).status_code == 404
    assert client.get("/api/v2/me").status_code == 404
    assert client.get("/api/v2/admin/users").status_code == 404
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hashlib.sha256(b"legado").hexdigest())
    ok = client.post("/api/session", json={"password": "legado"})
    assert ok.status_code == 200 and ok.json()["role"] == "admin"        # login antigo continua funcionando


def test_enabled_but_misconfigured_fails_closed_with_503(monkeypatch):
    v2_runtime.reset()
    monkeypatch.setenv("AUTH_V2_ENABLED", "true")
    for key in ("AUTH_V2_SIGNING_KEY", "AUTH_V2_DATABASE_URL", "AUTH_V2_DB_HOST"):
        monkeypatch.delenv(key, raising=False)
    client = TestClient(main_module.app)
    assert client.post("/api/v2/auth/login", json={"identifier": "a", "password": "b"}, headers=ORIGIN).status_code == 503
    assert client.get("/api/v2/auth/config").json()["enabled"] is False
    v2_runtime.reset()


# ------------------------------------------------------------------ login / sessão
def test_login_sets_hardened_cookie_and_returns_profile(env):
    rt, client, _ = env
    res = v2_login(client, "gabi_gerente")
    assert res.status_code == 200
    body = res.json()
    assert body["user"]["role"] == "gerente_loja" and body["mustChangePassword"] is False
    assert [u["name"] for u in body["units"]] == ["Ital - Loja A"]
    assert "password_hash" not in str(body) and "argon2" not in str(body)
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie


def test_secure_prefixed_cookie_in_production_mode():
    rt = make_runtime(cookie_secure=True)
    v2_runtime.set_runtime(rt)
    try:
        client = TestClient(main_module.app, base_url="https://testserver")
        res = client.post("/api/v2/auth/login", json={"identifier": "fabio_func", "password": PW["fabio_func"]},
                          headers={"origin": "https://testserver"})
        cookie = res.headers["set-cookie"]
        assert cookie.startswith("__Host-ital_sess=") and "Secure" in cookie and "HttpOnly" in cookie
    finally:
        v2_runtime.reset()


def test_login_failure_is_uniform_and_origin_is_enforced(env):
    rt, client, _ = env
    bad_pw = v2_login(client, "gabi_gerente", "errada-errada-1")
    unknown = v2_login(client, "nao_existe", "errada-errada-1")
    inactive = v2_login(client, "inativo")
    assert bad_pw.status_code == unknown.status_code == inactive.status_code == 401
    assert bad_pw.json() == unknown.json() == inactive.json()
    assert client.post("/api/v2/auth/login", json={"identifier": "gabi_gerente", "password": PW["gabi_gerente"]}).status_code == 403
    assert client.post("/api/v2/auth/login", json={"identifier": "gabi_gerente", "password": PW["gabi_gerente"]},
                       headers={"origin": "https://evil.example"}).status_code == 403


def test_login_rate_limit_returns_429_with_retry_after(env):
    rt, client, _ = env
    for i in range(20):
        v2_login(client, f"x{i}", "errada-errada-1", headers={"x-forwarded-for": "7.7.7.7"})
    res = v2_login(client, "gabi_gerente", headers={"x-forwarded-for": "7.7.7.7"})
    assert res.status_code == 429 and "retry-after" in res.headers


def test_me_requires_a_valid_session_and_never_leaks_hash(env):
    rt, client, _ = env
    assert client.get("/api/v2/me").status_code == 401
    v2_login(client, "fran_franqueado")
    me = client.get("/api/v2/me").json()
    assert {u["name"] for u in me["units"]} == {"Ital - Loja A", "Ital - Loja B"}
    assert "dados.apagar" not in me["permissions"] and me["canManageUsers"] is True
    assert "password_hash" not in str(me)


def test_first_access_blocks_everything_but_password_change(env):
    rt, client, _ = env
    res = v2_login(client, "primeiro")
    assert res.json()["mustChangePassword"] is True and "units" not in res.json()
    for path in ("/api/data", "/api/data/summary", "/api/session", "/api/price-overrides", "/api/potential/session"):
        r = client.get(path)
        assert r.status_code == 403 and r.headers.get("x-auth-action") == "change-password", path
    assert client.get("/api/v2/me").json()["mustChangePassword"] is True
    headers = csrf_of(res)
    weak = client.post("/api/v2/auth/change-password", json={"newPassword": "curta"}, headers=headers)
    assert weak.status_code == 422 and weak.json()["detail"]["problems"]
    ok = client.post("/api/v2/auth/change-password", json={"newPassword": "Nova-Senha-Forte-77"}, headers=headers)
    assert ok.status_code == 200 and ok.json()["mustChangePassword"] is False
    assert client.get("/api/data").status_code == 200
    assert rt.users.get_by_id(9)["is_first_login"] is False


def test_password_change_with_writes_disabled_is_a_safe_503():
    rt = make_runtime(writes=False)
    v2_runtime.set_runtime(rt)
    try:
        client = TestClient(main_module.app)
        res = v2_login(client, "primeiro")
        out = client.post("/api/v2/auth/change-password", json={"newPassword": "Nova-Senha-Forte-77"}, headers=csrf_of(res))
        assert out.status_code == 503 and out.headers["x-auth-blocked"] == "db-writes-disabled"
        assert rt.users.get_by_id(9)["is_first_login"] is True
    finally:
        v2_runtime.reset()


def test_csrf_and_origin_are_required_for_writes_but_not_reads(env):
    rt, client, _ = env
    res = v2_login(client, "ana_admin")
    assert client.post("/api/v2/auth/logout", headers=ORIGIN).status_code == 403                         # sem CSRF
    assert client.post("/api/v2/auth/logout", headers={"x-csrf-token": res.json()["csrfToken"]}).status_code == 403   # sem Origin
    assert client.post("/api/v2/auth/logout", headers={"x-csrf-token": "forjado", **ORIGIN}).status_code == 403
    assert client.get("/api/v2/me").status_code == 200
    # a rota LEGADA também exige CSRF quando a sessão é v2:
    assert client.delete("/api/data", headers=ORIGIN).status_code == 403


def test_logout_revokes_server_side_even_if_cookie_is_replayed(env):
    rt, client, _ = env
    res = v2_login(client, "fabio_func")
    stolen = client.cookies.get("ital_sess")
    assert client.post("/api/v2/auth/logout", headers=csrf_of(res)).status_code == 200
    replay = TestClient(main_module.app)
    replay.cookies.set("ital_sess", stolen)
    assert replay.get("/api/v2/me").status_code == 401
    assert replay.get("/api/data").status_code == 401


def test_legacy_delete_session_also_revokes_the_v2_session(env):
    rt, client, _ = env
    res = v2_login(client, "fabio_func")
    stolen = client.cookies.get("ital_sess")
    assert client.delete("/api/session", headers=csrf_of(res)).status_code == 200
    replay = TestClient(main_module.app)
    replay.cookies.set("ital_sess", stolen)
    assert replay.get("/api/v2/me").status_code == 401


def test_logout_all_ends_every_session_of_the_user(env):
    rt, client, _ = env
    res = v2_login(client, "fabio_func")
    other = TestClient(main_module.app)
    v2_login(other, "fabio_func")
    assert client.post("/api/v2/auth/logout-all", headers=csrf_of(res)).status_code == 200
    assert other.get("/api/v2/me").status_code == 401


def test_session_expires_by_inactivity_and_suspension_is_immediate(env):
    rt, client, clock = env
    v2_login(client, "fabio_func")
    rt.users.patch(5, is_active=False)
    assert client.get("/api/data").status_code == 401
    rt.users.patch(5, is_active=True)
    clock.advance(31 * 60)
    assert client.get("/api/data").status_code == 401


# ------------------------------------------------------------------ dados por unidade
def labels(body):
    return {r.get("loja") for r in body["rows"] if r.get("loja")}


def test_data_endpoint_scopes_by_account_not_by_cookie_or_browser(env):
    rt, client, _ = env
    v2_login(client, "gabi_gerente")
    client.cookies.set("ital_franchise_context", "forjado")                       # cookie legado forjado é ignorado
    body = client.get("/api/data").json()
    assert labels(body) == {"Ital - Loja A"}
    for marker in ("Loja B", "Loja C", "Desconhecida", "Sem Confirmacao"):
        assert marker not in client.get("/api/data").text
    assert body["rows"][0]["networkSummary"] is None


def test_data_endpoint_for_admin_returns_everything_and_service_roles_work(env):
    rt, client, _ = env
    v2_login(client, "ana_admin")
    assert len(client.get("/api/data").json()["rows"]) == len(payload_fixture()["rows"])


def test_employee_without_stores_receives_no_data(env):
    rt, client, _ = env
    v2_login(client, "sem_lojas")
    assert client.get("/api/data").json() == {"hasData": False, "rows": [], "reason": "sem_unidades_liberadas"}
    assert client.get("/api/data/summary").json()["hasData"] is False
    assert client.get("/api/data/catalog-chunk/2026-08").json()["catalogCube"] is None


def test_summary_and_chunk_endpoints_are_scoped(env):
    rt, client, _ = env
    v2_login(client, "fabio_func")
    summary = client.get("/api/data/summary")
    for marker in ("Loja B", "Loja C", "Desconhecida"):
        assert marker not in summary.text
    chunk = client.get("/api/data/catalog-chunk/2026-08").json()["catalogCube"]
    assert chunk["stores"] == ["Ital - Loja A"] and all(r[6] == 0 for r in chunk["records"] if r[5] == 1)


def test_financial_info_does_not_leak_to_employee_via_any_endpoint(env):
    rt, client, _ = env
    v2_login(client, "fabio_func")
    for path in ("/api/data", "/api/data/summary", "/api/data/catalog-chunk/2026-08"):
        text = client.get(path).text
        assert "999" not in text, path
    body = client.get("/api/data").json()
    assert body["rows"][0]["precoNum"] == 0


def test_user_with_two_stores_selects_one_and_cannot_select_foreign_unit(env):
    rt, client, _ = env
    res = v2_login(client, "fran_franqueado")
    assert labels(client.get("/api/data").json()) == {"Ital - Loja A", "Ital - Loja B"}
    assert client.post("/api/v2/unit/select", json={"unitId": 30}, headers=csrf_of(res)).status_code == 403
    assert client.post("/api/v2/unit/select", json={"unitId": 20}, headers=csrf_of(res)).status_code == 200
    assert labels(client.get("/api/data").json()) == {"Ital - Loja B"}
    sig = client.cookies.get("ital_unit").split(".", 1)[1]
    forged = TestClient(main_module.app)                                            # troca o ID mantendo a assinatura antiga
    forged.cookies.set("ital_sess", client.cookies.get("ital_sess"))
    forged.cookies.set("ital_unit", f"30.{sig}")
    assert labels(forged.get("/api/data").json()) == {"Ital - Loja A", "Ital - Loja B"}


def test_legacy_context_route_resolves_label_on_the_server(env):
    rt, client, _ = env
    res = v2_login(client, "fran_franqueado")
    ok = client.post("/api/access/context", json={"brandId": "ital", "store": "Ital - Loja B"}, headers=csrf_of(res))
    assert ok.status_code == 200
    assert labels(client.get("/api/data").json()) == {"Ital - Loja B"}
    foreign = client.post("/api/access/context", json={"brandId": "green", "store": "Green - Loja C"}, headers=csrf_of(res))
    assert foreign.status_code == 403


def test_price_override_authorization_uses_server_side_unit_permission(env, monkeypatch):
    rt, client, _ = env
    res = v2_login(client, "gabi_gerente")                                   # gerente tem precos.ajustar na loja A
    body = {"store": "Ital - Loja A", "item": "Tiramisu", "categoria": "Sobremesas", "price": 30}
    wrote = {}

    async def fake_read():
        return {}

    async def fake_write(value):
        wrote.update(value)
    monkeypatch.setattr(main_module, "read_price_overrides", fake_read)
    monkeypatch.setattr(main_module, "write_price_overrides", fake_write)
    assert client.post("/api/price-overrides", json=body, headers=csrf_of(res)).status_code == 200
    assert client.post("/api/price-overrides", json={**body, "store": "Ital - Loja B"}, headers=csrf_of(res)).status_code == 403
    assert client.post("/api/price-overrides", json=body, headers=ORIGIN).status_code == 403          # sem CSRF
    client.post("/api/v2/auth/logout", headers=csrf_of(res))
    res2 = v2_login(client, "fabio_func")                                    # funcionário: sem precos.ajustar
    assert client.post("/api/price-overrides", json=body, headers=csrf_of(res2)).status_code == 403


def test_admin_only_legacy_routes_stay_closed_to_restricted_v2_users(env):
    rt, client, _ = env
    res = v2_login(client, "fran_franqueado")
    for method, path in (("get", "/api/access-logs"), ("post", "/api/data/sync-now"), ("get", "/api/notifications/status"),
                         ("get", "/api/ifood/auth"), ("delete", "/api/data")):
        out = getattr(client, method)(path, headers=csrf_of(res))
        assert out.status_code in (401, 403), (path, out.status_code)
    assert client.get("/api/access-logs").status_code == 403


def test_potential_is_a_permission_not_a_shared_password(env):
    rt, client, _ = env
    v2_login(client, "fabio_func")
    assert client.get("/api/potential/session").json() == {"authorized": False}
    client.cookies.clear()
    v2_login(client, "fran_franqueado")
    assert client.get("/api/potential/session").json() == {"authorized": True}


# ------------------------------------------------------------------ coexistência com o login legado
def test_legacy_login_remains_available_and_clears_v2_cookie(env, monkeypatch):
    rt, client, _ = env
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("FRANCHISE_PASSWORD_HASH", hashlib.sha256(b"legado").hexdigest())
    v2_login(client, "gabi_gerente")
    assert client.cookies.get("ital_sess")
    legacy = client.post("/api/session", json={"password": "legado"})
    assert legacy.status_code == 200 and legacy.json()["role"] == "franchise"
    assert not client.cookies.get("ital_sess")                                  # sessão v2 encerrada no navegador


def test_stale_v2_cookie_falls_back_to_valid_legacy_session(env, monkeypatch):
    rt, client, _ = env
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hashlib.sha256(b"legado").hexdigest())
    client.post("/api/session", json={"password": "legado"})
    client.cookies.set("ital_sess", "lixo")
    assert client.get("/api/session").json()["role"] == "admin"


# ------------------------------------------------------------------ token de serviço (automações)
def test_service_token_only_unlocks_sync_routes(env):
    rt, client, _ = env
    token = "token-de-servico-fictico-0123456789"
    object.__setattr__(rt.settings, "service_token_sha256", hashlib.sha256(token.encode()).hexdigest())
    auth = {"authorization": f"Bearer {token}"}
    anon = TestClient(main_module.app)
    assert anon.get("/api/data", headers=auth).status_code == 200
    assert len(anon.get("/api/data", headers=auth).json()["rows"]) == len(payload_fixture()["rows"])
    assert anon.get("/api/data/summary", headers=auth).status_code == 200
    assert anon.get("/api/access-logs", headers=auth).status_code == 401
    assert anon.get("/api/notifications/status", headers=auth).status_code == 401
    assert anon.get("/api/data", headers={"authorization": "Bearer errado"}).status_code == 401
    assert anon.get("/api/data").status_code == 401


def test_service_token_disabled_when_not_configured(env):
    rt, client, _ = env
    anon = TestClient(main_module.app)
    assert anon.get("/api/data", headers={"authorization": "Bearer qualquer"}).status_code == 401


# ------------------------------------------------------------------ redefinição por HTTP
def test_forgot_password_response_is_identical_for_existing_and_unknown_accounts(env):
    rt, client, _ = env
    sent = []
    rt.mailer = lambda to, subject, body: sent.append((to, body)) or True
    known = client.post("/api/v2/auth/forgot", json={"identifier": "fabio_func"}, headers=ORIGIN)
    unknown = client.post("/api/v2/auth/forgot", json={"identifier": "nao_existe"}, headers=ORIGIN)
    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    assert len(sent) == 1 and sent[0][0] == "fabio@teste.invalid" and "redefinir-senha?token=" in sent[0][1]


def test_reset_flow_over_http_is_single_use(env):
    rt, client, _ = env
    token = rt.auth.issue_reset_token(5, by=1)
    assert client.get("/api/v2/auth/reset/check", params={"token": token}).json() == {"valid": True}
    weak = client.post("/api/v2/auth/reset", json={"token": token, "newPassword": "curta"}, headers=ORIGIN)
    assert weak.status_code == 422
    ok = client.post("/api/v2/auth/reset", json={"token": token, "newPassword": "Senha-Redefinida-Forte-3"}, headers=ORIGIN)
    assert ok.status_code == 200
    again = client.post("/api/v2/auth/reset", json={"token": token, "newPassword": "Outra-Redefinida-Forte-4"}, headers=ORIGIN)
    assert again.status_code == 401
    assert client.get("/api/v2/auth/reset/check", params={"token": token}).json() == {"valid": False}
    assert v2_login(client, "fabio_func", "Senha-Redefinida-Forte-3").status_code == 200


# ------------------------------------------------------------------ administração
def test_user_management_is_server_enforced(env):
    rt, client, _ = env
    res = v2_login(client, "fabio_func")                                         # funcionário
    assert client.get("/api/v2/admin/users").status_code == 403
    assert client.post("/api/v2/admin/users", json={"username": "novo_user", "role": "funcionario"}, headers=csrf_of(res)).status_code == 403


def test_superadmin_creates_user_and_issues_individual_reset_link(env):
    rt, client, _ = env
    res = v2_login(client, "matheus_leme")
    overview = client.get("/api/v2/admin/users").json()
    assert "password_hash" not in str(overview) and "argon2" not in str(overview)
    assert overview["capabilities"]["writesEnabled"] is True
    created = client.post("/api/v2/admin/users", headers=csrf_of(res), json={
        "username": "novo_func", "email": "novo@teste.invalid", "nome": "Novo", "role": "funcionario", "unitIds": [10]})
    assert created.status_code == 201 and created.json()["isFirstLogin"] is True
    uid = created.json()["id"]
    new_row = rt.users.get_by_id(uid)
    assert new_row["password_hash"].startswith("$argon2id$") and new_row["is_first_login"] is True
    link = client.post(f"/api/v2/admin/users/{uid}/reset-link", headers=csrf_of(res))
    assert link.status_code == 200 and "/redefinir-senha?token=" in link.json()["url"]
    token = link.json()["url"].split("token=")[1]
    other = TestClient(main_module.app)
    assert other.post("/api/v2/auth/reset", json={"token": token, "newPassword": "Senha-Segura-Final-5x"}, headers=ORIGIN).status_code == 200
    assert v2_login(other, "novo_func", "Senha-Segura-Final-5x").json()["mustChangePassword"] is False


def test_admin_cannot_see_passwords_or_hashes_anywhere(env):
    rt, client, _ = env
    res = v2_login(client, "matheus_leme")
    blobs = [client.get("/api/v2/admin/users").text, client.get("/api/v2/admin/audit").text]
    uid = 5
    blobs.append(client.post(f"/api/v2/admin/users/{uid}/suspend", headers=csrf_of(res)).text)
    blobs.append(client.post(f"/api/v2/admin/users/{uid}/reactivate", headers=csrf_of(res)).text)
    joined = " ".join(blobs)
    for secret in list(PW.values()) + ["$argon2", "password_hash"]:
        assert secret not in joined


def test_admin_write_routes_return_clear_blocker_when_db_writes_not_authorized():
    rt = make_runtime(writes=False)
    v2_runtime.set_runtime(rt)
    try:
        client = TestClient(main_module.app)
        res = v2_login(client, "matheus_leme")
        out = client.post("/api/v2/admin/users", headers=csrf_of(res), json={"username": "novo_func", "role": "funcionario"})
        assert out.status_code == 503 and out.headers["x-auth-blocked"] == "db-writes-disabled"
        assert client.get("/api/v2/admin/users").json()["capabilities"]["writesEnabled"] is False
    finally:
        v2_runtime.reset()


def test_session_revocation_by_admin_and_audit_trail(env):
    rt, client, _ = env
    victim = TestClient(main_module.app)
    v2_login(victim, "fabio_func")
    res = v2_login(client, "matheus_leme")
    assert client.post("/api/v2/admin/users/5/revoke-sessions", headers=csrf_of(res)).status_code == 200
    assert victim.get("/api/v2/me").status_code == 401
    events = client.get("/api/v2/admin/audit").json()["events"]
    assert any(e["type"] == "sessoes_revogadas_admin" and e["user_id"] == 5 for e in events)
    assert not any("senha" in str(e).lower() and "Test" in str(e) for e in events)


# ------------------------------------------------------------------ scripts de sincronização (credencial de serviço)
def test_sync_script_uses_bearer_service_token_without_shared_password(monkeypatch):
    import requests
    from scripts import sync_postgres_pausados as sync
    monkeypatch.setenv("DASHBOARD_SERVICE_TOKEN", "tok-servico-fictício")
    monkeypatch.delenv("DASHBOARD_ADMIN_PASSWORD", raising=False)
    credential = sync.automation_credential()
    session = requests.Session()
    sync.login(session, "https://exemplo.invalid", credential)                       # NÃO faz nenhuma chamada de rede
    assert session.headers["Authorization"] == "Bearer tok-servico-fictício"


def test_sync_script_keeps_legacy_password_behavior_without_service_token(monkeypatch):
    from scripts import sync_postgres_pausados as sync
    monkeypatch.delenv("DASHBOARD_SERVICE_TOKEN", raising=False)
    monkeypatch.setenv("DASHBOARD_ADMIN_PASSWORD", "senha-legada-ficticia")
    assert sync.automation_credential() == "senha-legada-ficticia"
    monkeypatch.delenv("DASHBOARD_ADMIN_PASSWORD")
    with pytest.raises(SystemExit):
        sync.automation_credential()


def test_network_wide_manager_context_is_accepted_without_unit_cookie(env):
    """gestor_rede sem unidades vê a rede; escolher uma loja na tela é só filtro visual (não gera cookie de unidade)."""
    rt, _, clock = env
    users = make_users() + [{**make_users()[0], "id": 11, "username": "rede_gestor", "email": "rede@teste.invalid",
                              "role": "gestor_rede", "id_unidades": []}]
    for u in users:
        if u["username"] == "rede_gestor":
            from auth_v2_support import _h
            u["password_hash"] = _h("rede_gestor")
    rt2 = make_runtime(users=users, clock=clock)
    v2_runtime.set_runtime(rt2)
    client = TestClient(main_module.app)
    res = v2_login(client, "rede_gestor")
    assert res.status_code == 200
    ok = client.post("/api/access/context", json={"brandId": "ital", "store": "Ital - Loja B"}, headers=csrf_of(res))
    assert ok.status_code == 200
    assert client.cookies.get("ital_unit") is None
    assert "Ital - Loja A" in labels(client.get("/api/data").json())
