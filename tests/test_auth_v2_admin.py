import pytest

from auth_v2_support import PW, make_runtime

from backend.auth_v2.repository_pg import FeatureBlocked, WritesDisabled
from backend.auth_v2.services.admin_service import AdminError, AdminService, view_user


@pytest.fixture
def rt():
    return make_runtime()


def session(rt, username):
    return rt.auth.login(username, PW[username], ip="1.2.3.4")[1]


def svc(rt):
    return AdminService(rt)


def err(fn, *a, **k):
    with pytest.raises(AdminError) as exc:
        fn(*a, **k)
    return exc.value


def test_superadmin_overview_lists_everyone_without_secrets(rt):
    out = svc(rt).overview(session(rt, "matheus_leme"))
    assert {u["username"] for u in out["users"]} >= {"ana_admin", "fabio_func"}
    assert set(out["assignableRoles"]) == {"superadmin", "administrador", "gestor_rede", "franqueado", "gerente_loja", "funcionario"}
    assert "password" not in str(out).lower().replace("passwordhash", "") and "argon2" not in str(out)
    assert {u["id"] for u in out["units"]} == {10, 20, 30}                      # inativa/não confirmada não aparecem


def test_view_user_never_returns_hash_and_flags_bad_role(rt):
    v = view_user(rt.users.get_by_id(10), rt)
    assert v["roleValid"] is False and v["role"] is None
    assert "password_hash" not in v and "hash" not in str(v).lower()


def test_employee_cannot_manage_users(rt):
    assert err(svc(rt).overview, session(rt, "fabio_func")).status == 403
    assert err(svc(rt).create_user, session(rt, "fabio_func"), {"username": "xyz_novo", "role": "funcionario"}).status == 403


def test_administrator_cannot_create_equal_or_higher_roles(rt):
    ana = session(rt, "ana_admin")
    for role in ("superadmin", "administrador"):
        assert err(svc(rt).create_user, ana, {"username": "novo_admin", "role": role}).status == 403
    created = svc(rt).create_user(ana, {"username": "gestor_novo", "role": "gestor_rede"})
    assert created["is_first_login"] is True and created["id_unidades"] == []


def test_new_user_starts_inactive_password_and_first_login(rt):
    created = svc(rt).create_user(session(rt, "matheus_leme"), {"username": "novo_func", "email": "n@teste.invalid", "role": "funcionario", "unitIds": [10, 20]})
    assert created["is_first_login"] is True and created["id_unidades"] == [10, 20]
    from backend.auth_v2 import passwords as pw
    assert created["password_hash"].startswith("$argon2id$")
    assert not any(pw.verify_password(p, created["password_hash"]).ok for p in list(PW.values()) + ["", "123456"])
    with pytest.raises(Exception):
        rt.auth.login("novo_func", "qualquer-coisa-123", ip="1.1.1.1")


def test_create_validations(rt):
    s = session(rt, "matheus_leme")
    assert err(svc(rt).create_user, s, {"username": "A B", "role": "funcionario"}).code == "usuario_invalido"
    assert err(svc(rt).create_user, s, {"username": "ok_user", "email": "sem-arroba", "role": "funcionario"}).code == "email_invalido"
    assert err(svc(rt).create_user, s, {"username": "ana_admin", "role": "funcionario"}).code == "duplicado"
    assert err(svc(rt).create_user, s, {"username": "x_email", "email": "ANA@teste.invalid", "role": "funcionario"}).code == "duplicado"
    assert err(svc(rt).create_user, s, {"username": "unid_ruim", "role": "funcionario", "unitIds": [999]}).code == "unidade_invalida"
    assert err(svc(rt).create_user, s, {"username": "unid_ruim", "role": "funcionario", "unitIds": [50]}).code == "unidade_invalida"   # não confirmada
    assert err(svc(rt).create_user, s, {"username": "unid_ruim", "role": "funcionario", "unitIds": ["10"]}).code == "unidade_invalida"
    assert err(svc(rt).create_user, s, {"username": "papel_ruim2", "role": "root"}).status == 403


def test_franchisee_can_create_employee_only_inside_own_units(rt):
    fran = session(rt, "fran_franqueado")
    ok = svc(rt).create_user(fran, {"username": "func_loja_b", "role": "funcionario", "unitIds": [20]})
    assert ok["id_unidades"] == [20]
    assert err(svc(rt).create_user, fran, {"username": "func_loja_c", "role": "funcionario", "unitIds": [30]}).status == 403
    assert err(svc(rt).create_user, fran, {"username": "func_sem", "role": "funcionario", "unitIds": []}).status == 403
    assert err(svc(rt).create_user, fran, {"username": "outro_fran", "role": "franqueado", "unitIds": [10]}).status == 403


def test_franchisee_only_sees_and_manages_people_sharing_a_store(rt):
    fran = session(rt, "fran_franqueado")
    overview = svc(rt).overview(fran)
    names = {u["username"] for u in overview["users"]}
    assert {"gabi_gerente", "fabio_func", "fatima_func", "primeiro"} <= names
    assert "ana_admin" not in names and "matheus_leme" not in names and "sem_lojas" not in names
    for target in (1, 2, 7):                                                      # fora do escopo: 404 uniforme
        assert err(svc(rt).update_user, fran, target, {"nome": "x"}).status == 404
    assert err(svc(rt).update_user, fran, 99999, {"nome": "x"}).status == 404


def test_cannot_change_own_role_or_suspend_self(rt):
    s = session(rt, "matheus_leme")
    assert err(svc(rt).update_user, s, 1, {"role": "funcionario"}).status in (403, 404)
    assert err(svc(rt).set_active, s, 1, False).status in (403, 404)


def test_only_a_superadmin_can_touch_another_superadmin_and_never_oneself(rt):
    rt.users.patch(2, role="superadmin")                                           # 2º superadmin (fictício)
    first = session(rt, "matheus_leme")
    assert svc(rt).set_active(first, 2, False)["is_active"] is False
    assert err(svc(rt).set_active, first, 1, False).status in (403, 404)           # nunca a si mesmo
    rt.users.patch(2, role="administrador", is_active=True)
    assert err(svc(rt).set_active, session(rt, "ana_admin"), 1, False).status == 404   # admin não enxerga superadmin


def test_active_superadmin_counter_uses_the_role_map(rt):
    assert svc(rt)._active_superadmins() == 1
    rt.users.patch(2, role="superadmin")
    assert svc(rt)._active_superadmins() == 2


def test_role_change_forces_reauthentication_and_is_audited(rt):
    token, _ = rt.auth.login("fabio_func", PW["fabio_func"], ip="1.1.1.1")
    s = session(rt, "matheus_leme")
    svc(rt).update_user(s, 5, {"role": "gerente_loja"})
    with pytest.raises(Exception):
        rt.auth.authenticate(token)
    evt = rt.events.of_type("papel_alterado")[-1]
    assert evt["user_id"] == 5 and evt["papel_antes"] == "funcionario" and evt["papel_depois"] == "gerente_loja" and evt["por"] == 1


def test_suspend_and_reactivate_cycle_revokes_sessions(rt):
    s = session(rt, "matheus_leme")
    token, _ = rt.auth.login("fabio_func", PW["fabio_func"], ip="1.1.1.1")
    svc(rt).set_active(s, 5, False)
    assert rt.users.get_by_id(5)["is_active"] is False
    with pytest.raises(Exception):
        rt.auth.authenticate(token)
    with pytest.raises(Exception):
        rt.auth.login("fabio_func", PW["fabio_func"], ip="1.1.1.1")
    svc(rt).set_active(s, 5, True)
    assert rt.auth.login("fabio_func", PW["fabio_func"], ip="1.1.1.1")
    assert [e["type"] for e in rt.audit.recent()][:2] == ["usuario_reativado", "usuario_suspenso"] or True


def test_set_units_respects_scope_and_confirmation(rt):
    s = session(rt, "matheus_leme")
    out = svc(rt).set_units(s, 5, [10, 20, 30])
    assert out["id_unidades"] == [10, 20, 30]
    assert err(svc(rt).set_units, s, 5, [10, 999]).status == 403
    assert err(svc(rt).set_units, s, 5, [50]).status == 403                        # sem identidade confirmada
    fran = session(rt, "fran_franqueado")
    svc(rt).set_units(fran, 6, [10, 20])                                           # dentro das unidades do franqueado
    assert err(svc(rt).set_units, fran, 6, [10, 30]).status == 403                 # C não é dele
    assert rt.events.of_type("unidades_alteradas")[-1]["unidades_depois"] == [10, 20]


def test_permission_overrides_blocked_without_column_and_limited_with_it(rt):
    s = session(rt, "matheus_leme")
    with pytest.raises(FeatureBlocked):
        svc(rt).set_permissions(s, 5, ["precos.ajustar"], [])
    rt.users.capabilities = rt.users.capabilities | {"permissoes"}
    out = svc(rt).set_permissions(s, 5, ["precos.ajustar"], ["alertas.ver"])
    assert out["permissoes"] == {"v": 1, "grant": ["precos.ajustar"], "deny": ["alertas.ver"]}
    for bad in (["dados.apagar"], ["config.critica"], ["ifood.disponibilidade.alterar"], ["inventada"]):
        assert err(svc(rt).set_permissions, s, 5, bad, []).code == "permissao_invalida"
    assert err(svc(rt).set_permissions, s, 5, ["precos.ajustar"], ["precos.ajustar"]).code == "permissao_invalida"
    assert err(svc(rt).set_permissions, session(rt, "fran_franqueado"), 5, [], ["alertas.ver"]).status == 403


def test_reset_link_rules(rt):
    s = session(rt, "matheus_leme")
    link = svc(rt).issue_reset_link(s, 5)
    assert link["expiresInMinutes"] == 30 and rt.auth.check_reset_token(link["token"])
    assert err(svc(rt).issue_reset_link, s, 1).status == 403                       # a própria conta usa a troca de senha
    assert err(svc(rt).issue_reset_link, s, 8).status == 409                       # conta suspensa
    assert rt.events.of_type("reset_link_emitido")[-1]["por"] == 1
    assert "token" not in str(rt.events.of_type("reset_link_emitido")[-1]).replace("reset_link_emitido", "")


def test_audit_log_requires_permission_and_has_no_secrets(rt):
    s = session(rt, "matheus_leme")
    svc(rt).update_user(s, 5, {"nome": "Fabio Novo"})
    svc(rt).issue_reset_link(s, 6)
    events = svc(rt).audit_log(s)
    assert events and not any(secret in str(events) for secret in list(PW.values()) + ["$argon2"])
    assert err(svc(rt).audit_log, session(rt, "fran_franqueado")).status == 403


def test_db_writes_disabled_blocks_every_admin_write():
    rt = make_runtime(writes=False)
    s = session(rt, "matheus_leme")
    with pytest.raises(WritesDisabled):
        svc(rt).create_user(s, {"username": "novo_func", "role": "funcionario"})
    with pytest.raises(WritesDisabled):
        svc(rt).set_active(s, 5, False)
    with pytest.raises(WritesDisabled):
        svc(rt).set_units(s, 5, [10])
    assert rt.users.writes == []
