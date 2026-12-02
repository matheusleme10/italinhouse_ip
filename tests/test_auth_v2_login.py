import pytest

from auth_v2_support import PW, Clock, make_runtime, make_users

from backend.auth_v2 import passwords as pw
from backend.auth_v2.services.auth_service import (AuthError, PasswordChangeRequired, TooManyAttempts, WeakPassword)
from backend.auth_v2.repository_pg import WritesDisabled


@pytest.fixture
def rt():
    return make_runtime()


def login(rt, ident, password, ip="9.9.9.9"):
    return rt.auth.login(ident, password, ip=ip)


def test_login_by_username(rt):
    token, session = login(rt, "ana_admin", PW["ana_admin"])
    assert session.role == "administrador"                 # 'ADMIN' no banco => administrador (nunca superadmin)
    assert rt.auth.authenticate(token).user["id"] == 2


def test_login_by_email_case_insensitive(rt):
    _, session = login(rt, "  Fran@TESTE.invalid ", PW["fran_franqueado"])
    assert session.user["username"] == "fran_franqueado"


def test_login_username_case_insensitive(rt):
    _, session = login(rt, "MATHEUS_LEME", PW["matheus_leme"])
    assert session.role == "superadmin"


def test_wrong_password_and_unknown_user_have_identical_public_error(rt):
    errors = []
    for ident, pwd in (("ana_admin", "errada-errada-1"), ("ninguem", "qualquer-coisa-1"), ("", "x"), (None, None)):
        with pytest.raises(AuthError) as exc:
            login(rt, ident, pwd)
        errors.append(str(exc.value))
    assert len(set(errors)) == 1


def test_inactive_account_is_denied_even_with_correct_password(rt):
    with pytest.raises(AuthError):
        login(rt, "inativo", PW["inativo"])
    assert any(e["motivo"] == "conta_inativa" for e in rt.events.of_type("login_falha"))


def test_unknown_or_hostile_role_never_authenticates(rt):
    with pytest.raises(AuthError):
        login(rt, "papel_ruim", PW["papel_ruim"])


def test_sha256_unsalted_legacy_hash_is_refused(rt):
    import hashlib
    rt.users.patch(2, password_hash=hashlib.sha256(b"x").hexdigest())
    with pytest.raises(AuthError):
        login(rt, "ana_admin", "x")
    assert any(e["motivo"] == "formato_de_senha_nao_suportado" for e in rt.events.of_type("login_falha"))


def test_argon2id_is_the_stored_format(rt):
    assert rt.users.get_by_id(1)["password_hash"].startswith("$argon2id$")
    assert pw.hash_password("Qualquer-Senha-1!").startswith("$argon2id$")


def test_first_login_session_can_only_change_password(rt):
    token, session = login(rt, "primeiro", PW["primeiro"])
    assert session.must_change_password is True
    with pytest.raises(PasswordChangeRequired):
        rt.auth.authenticate(token)                         # qualquer rota normal
    first = rt.auth.authenticate(token, allow_first_login=True)
    assert first.must_change_password is True


def test_first_access_password_change_updates_flag_and_revokes_previous_sessions(rt):
    old_token, session = login(rt, "primeiro", PW["primeiro"])
    new_token, fresh = rt.auth.change_password(session, None, "Nova-Senha-Forte-77")
    assert fresh.must_change_password is False
    assert rt.users.get_by_id(9)["is_first_login"] is False
    assert rt.users.get_by_id(9)["password_hash"].startswith("$argon2id$")
    with pytest.raises(AuthError):
        rt.auth.authenticate(old_token, allow_first_login=True)        # sessão anterior invalidada
    assert rt.auth.authenticate(new_token).user["id"] == 9
    login(rt, "primeiro", "Nova-Senha-Forte-77")                        # a nova senha vale; a antiga não
    with pytest.raises(AuthError):
        login(rt, "primeiro", PW["primeiro"])


@pytest.mark.parametrize("bad", ["curta1A!", "senhasemnumeroenenhumsimbolo", "aaaaaaaaaaaa1", "primeiro-teste-123"])
def test_weak_new_passwords_are_rejected(rt, bad):
    _, session = login(rt, "primeiro", PW["primeiro"])
    with pytest.raises(WeakPassword):
        rt.auth.change_password(session, None, bad)
    assert rt.users.get_by_id(9)["is_first_login"] is True              # nada mudou


def test_new_password_cannot_equal_current(rt):
    _, session = login(rt, "primeiro", PW["primeiro"])
    with pytest.raises(WeakPassword):
        rt.auth.change_password(session, None, PW["primeiro"])


def test_normal_password_change_requires_current_password(rt):
    _, session = login(rt, "ana_admin", PW["ana_admin"])
    with pytest.raises(AuthError):
        rt.auth.change_password(session, "senha-atual-errada-1", "Outra-Senha-Forte-55")
    token, _ = rt.auth.change_password(session, PW["ana_admin"], "Outra-Senha-Forte-55")
    assert rt.auth.authenticate(token)


def test_password_change_is_blocked_while_db_writes_are_not_authorized():
    rt = make_runtime(writes=False)
    _, session = login(rt, "primeiro", PW["primeiro"])
    with pytest.raises(WritesDisabled):
        rt.auth.change_password(session, None, "Nova-Senha-Forte-77")
    assert rt.users.writes == []


def test_expired_session_by_absolute_limit_and_idle():
    clock = Clock()
    rt = make_runtime(clock=clock)
    token, _ = login(rt, "fabio_func", PW["fabio_func"])
    clock.advance(31 * 60)                                              # inatividade (30 min)
    with pytest.raises(AuthError):
        rt.auth.authenticate(token)
    token, _ = login(rt, "fabio_func", PW["fabio_func"])
    for _ in range(20):                                                 # mantém ativo, mas teto absoluto de 8 h vence
        clock.advance(25 * 60)
        try:
            refreshed = rt.auth.authenticate(token).refreshed_token
            token = refreshed or token
        except AuthError:
            break
    else:
        pytest.fail("a sessão deveria expirar pelo teto absoluto")


def test_admin_idle_window_is_shorter():
    clock = Clock()
    rt = make_runtime(clock=clock)
    admin_token, _ = login(rt, "ana_admin", PW["ana_admin"])
    emp_token, _ = login(rt, "fabio_func", PW["fabio_func"])
    clock.advance(20 * 60)
    with pytest.raises(AuthError):
        rt.auth.authenticate(admin_token)
    assert rt.auth.authenticate(emp_token)


def test_logout_revokes_only_that_session(rt):
    t1, s1 = login(rt, "fabio_func", PW["fabio_func"])
    t2, _ = login(rt, "fabio_func", PW["fabio_func"])
    rt.auth.logout(s1)
    with pytest.raises(AuthError):
        rt.auth.authenticate(t1)
    assert rt.auth.authenticate(t2)


def test_logout_all_revokes_every_session(rt):
    tokens = [login(rt, "fabio_func", PW["fabio_func"])[0] for _ in range(2)]
    rt.auth.logout_all(5)
    for t in tokens:
        with pytest.raises(AuthError):
            rt.auth.authenticate(t)


def test_suspending_account_kills_existing_session_immediately(rt):
    token, _ = login(rt, "fabio_func", PW["fabio_func"])
    rt.users.patch(5, is_active=False)
    with pytest.raises(AuthError):
        rt.auth.authenticate(token)


def test_role_downgrade_in_database_applies_on_next_request(rt):
    token, _ = login(rt, "ana_admin", PW["ana_admin"])
    rt.users.patch(2, role="desconhecido")
    with pytest.raises(AuthError):
        rt.auth.authenticate(token)


def test_database_password_reset_by_dba_invalidates_sessions(rt):
    token, _ = login(rt, "fabio_func", PW["fabio_func"])
    rt.users.patch(5, password_hash=pw.hash_password("Novo-Hash-Do-Dba-1!", fast_for_tests=True))
    with pytest.raises(AuthError):
        rt.auth.authenticate(token)


def test_tampered_or_foreign_tokens_are_rejected(rt):
    token, _ = login(rt, "ana_admin", PW["ana_admin"])
    body, sig = token.split(".")
    for bad in (token[:-2] + "xx", body + ".AAAA", "lixo", "", None, token + "."):
        with pytest.raises(AuthError):
            rt.auth.authenticate(bad)
    reset = rt.auth.issue_reset_token(2)
    with pytest.raises(AuthError):
        rt.auth.authenticate(reset)                                     # token de OUTRO propósito não vira sessão


def test_brute_force_locks_account_even_for_correct_password(rt):
    for _ in range(5):
        with pytest.raises(AuthError):
            login(rt, "fabio_func", "errada-errada-1", ip="1.1.1.1")
    with pytest.raises(AuthError):
        login(rt, "fabio_func", PW["fabio_func"], ip="2.2.2.2")         # senha certa, conta bloqueada
    assert rt.events.of_type("conta_bloqueada")


def test_lockout_applies_to_unknown_usernames_too_without_enumeration(rt):
    for _ in range(6):
        with pytest.raises(AuthError):
            login(rt, "nao_existe", "errada-errada-1", ip="3.3.3.3")
    assert rt.events.of_type("conta_bloqueada")


def test_lock_expires_and_success_resets_counter():
    clock = Clock()
    rt = make_runtime(clock=clock)
    for _ in range(5):
        with pytest.raises(AuthError):
            login(rt, "fabio_func", "errada-errada-1")
    clock.advance(16 * 60)
    assert login(rt, "fabio_func", PW["fabio_func"])


def test_ip_rate_limit_returns_429_semantics(rt):
    for i in range(20):
        with pytest.raises(AuthError):
            login(rt, f"user{i}", "errada-errada-1", ip="8.8.8.8")
    with pytest.raises(TooManyAttempts) as exc:
        login(rt, "fabio_func", PW["fabio_func"], ip="8.8.8.8")
    assert exc.value.retry_after > 0


def test_events_never_contain_secrets(rt):
    login(rt, "ana_admin", PW["ana_admin"])
    try:
        login(rt, "ana_admin", "errada-errada-1")
    except AuthError:
        pass
    blob = repr(rt.events.events)
    for secret in list(PW.values()) + ["$argon2", "errada-errada-1"]:
        assert secret not in blob


# ----------------------------------------------------------------- redefinição de senha
def test_reset_link_is_single_use_and_expires():
    clock = Clock()
    rt = make_runtime(clock=clock)
    token = rt.auth.issue_reset_token(5, by=1)
    assert rt.auth.check_reset_token(token) is True
    rt.auth.confirm_reset(token, "Senha-Redefinida-Forte-3")
    assert rt.auth.check_reset_token(token) is False
    with pytest.raises(AuthError):
        rt.auth.confirm_reset(token, "Outra-Redefinida-Forte-4")
    token2 = rt.auth.issue_reset_token(5, by=1)
    clock.advance(31 * 60)
    with pytest.raises(AuthError):
        rt.auth.confirm_reset(token2, "Mais-Uma-Redefinida-Forte-5")


def test_new_reset_link_replaces_previous_one(rt):
    first = rt.auth.issue_reset_token(5)
    second = rt.auth.issue_reset_token(5)
    assert rt.auth.check_reset_token(first) is False
    assert rt.auth.check_reset_token(second) is True


def test_reset_kills_sessions_and_clears_first_login(rt):
    session_token, _ = login(rt, "primeiro", PW["primeiro"])
    link = rt.auth.issue_reset_token(9, by=1)
    rt.auth.confirm_reset(link, "Senha-Redefinida-Forte-3")
    with pytest.raises(AuthError):
        rt.auth.authenticate(session_token, allow_first_login=True)
    assert rt.users.get_by_id(9)["is_first_login"] is False


def test_reset_is_refused_for_suspended_or_invalid_role_accounts(rt):
    with pytest.raises(AuthError):
        rt.auth.issue_reset_token(8)                                    # inativo
    with pytest.raises(AuthError):
        rt.auth.issue_reset_token(10)                                   # papel inválido
    token = rt.auth.issue_reset_token(5)
    rt.users.patch(5, is_active=False)
    with pytest.raises(AuthError):
        rt.auth.confirm_reset(token, "Senha-Redefinida-Forte-3")


def test_forgot_password_is_uniform_and_rate_limited(rt):
    user, token = rt.auth.request_reset("fabio@teste.invalid", ip="4.4.4.4")
    assert user["id"] == 5 and token
    assert rt.auth.request_reset("nao_existe@x.invalid", ip="4.4.4.4") == (None, None)
    assert rt.auth.request_reset("inativo", ip="4.4.4.4") == (None, None)
    for _ in range(6):
        rt.auth.request_reset("fabio_func", ip="5.5.5.5")
    assert rt.auth.request_reset("fabio_func", ip="5.5.5.5") == (None, None)


def test_weak_password_in_reset_is_rejected_and_link_survives(rt):
    token = rt.auth.issue_reset_token(5)
    with pytest.raises(WeakPassword):
        rt.auth.confirm_reset(token, "curta")
    assert rt.auth.check_reset_token(token) is True
