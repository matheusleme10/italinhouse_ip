import json

import pytest

from auth_v2_support import clone, make_runtime, make_units, payload_fixture

from backend.auth_v2.data_scope import Resolver, build_scope, scope_chunk, scope_payload, scope_summary

OTHER_STORE_MARKERS = ["Loja B", "Loja C", "Sem Confirmacao", "Loja Desconhecida", "Loja Inativa"]


def scope_for(rt, username, selected=None):
    user = next(u for u in rt.users.list_users() if u["username"] == username)
    return build_scope(user, rt.ctx(), selected)


def labels(payload):
    return {r.get("loja") for r in payload["rows"] if r.get("loja")}


def text(payload):
    return json.dumps(payload, ensure_ascii=False)


@pytest.fixture
def rt():
    return make_runtime()


def test_superadmin_and_admin_see_the_whole_network_even_unresolved_labels(rt):
    for name in ("matheus_leme", "ana_admin"):
        scope = scope_for(rt, name)
        assert scope.network_wide and scope.network_financial
        out = scope_payload(payload_fixture(), scope)
        assert labels(out) == set(labels(payload_fixture()))
        assert out["rows"][0]["networkSummary"] == {"pausedRevenue": 999, "paused": 9}


def test_employee_without_stores_gets_nothing(rt):
    scope = scope_for(rt, "sem_lojas")
    assert scope.empty and not scope.network_wide
    out = scope_payload(payload_fixture(), scope)
    assert out["totalRows"] == 0 and not labels(out)
    assert "Loja" not in text(out)


def test_single_store_user_never_receives_other_stores_anywhere_in_payload(rt):
    out = scope_payload(payload_fixture(), scope_for(rt, "gabi_gerente"))
    assert labels(out) == {"Ital - Loja A"}
    blob = text(out)
    for marker in OTHER_STORE_MARKERS:
        assert marker not in blob, marker
    meta = out["rows"][0]
    assert meta["networkSummary"] is None and meta["networkHistory"] == [] and meta["forneriaSummaryHistory"] == []
    assert [e["label"] for e in meta["unitHistory"]] == ["Ital - Loja A"]
    assert meta["catalogCube"]["stores"] == ["Ital - Loja A"]


def test_user_with_several_stores_sees_exactly_those(rt):
    out = scope_payload(payload_fixture(), scope_for(rt, "fran_franqueado"))
    assert labels(out) == {"Ital - Loja A", "Ital - Loja B"}
    assert "Loja C" not in text(out) and "Sem Confirmacao" not in text(out)
    assert out["rows"][0]["catalogCube"]["stores"] == ["Ital - Loja A", "Ital - Loja B"]


def test_several_employees_of_same_store_see_the_same_single_store(rt):
    seen = [labels(scope_payload(payload_fixture(), scope_for(rt, u))) for u in ("gabi_gerente", "fabio_func", "fatima_func")]
    assert seen == [{"Ital - Loja A"}] * 3


def test_selected_unit_narrows_but_cannot_widen(rt):
    narrowed = scope_payload(payload_fixture(), scope_for(rt, "fran_franqueado", selected=20))
    assert labels(narrowed) == {"Ital - Loja B"}
    forged = scope_payload(payload_fixture(), scope_for(rt, "fabio_func", selected=20))      # 20 não é dele
    assert labels(forged) == {"Ital - Loja A"}
    assert scope_for(rt, "fabio_func", selected=True).selected_unit is None
    assert scope_for(rt, "fabio_func", selected="10").selected_unit is None


def test_unconfirmed_inactive_or_unknown_unit_links_grant_nothing(rt):
    rt.users.patch(5, id_unidades=[50, 40, 999])
    scope = scope_for(rt, "fabio_func")
    assert scope.empty and scope.unit_ids == frozenset()
    assert scope.pending_units == frozenset({50}) or scope.pending_units == frozenset()
    assert "Loja" not in text(scope_payload(payload_fixture(), scope))


def test_financial_values_are_zeroed_without_permission_and_kept_with_it(rt):
    func = scope_payload(payload_fixture(), scope_for(rt, "fabio_func"))          # funcionário: sem financeiro.ver
    meta = func["rows"][0]
    assert func["rows"][0]["precoNum"] == 0 and func["rows"][0]["preco"] == ""
    assert all(e["pausedRevenue"] == 0 for e in meta["unitHistory"])
    assert all(e["precoNum"] == 0 for e in meta["catalogRows"] + meta["catalogHistory"] + meta["productHistory"])
    assert all(rec[6] == 0 for rec in meta["catalogCube"]["records"] if rec[5] == 1)
    assert "999" not in text(func) and "125" not in text(func).replace("1250", "")
    gerente = scope_payload(payload_fixture(), scope_for(rt, "gabi_gerente"))     # gerente: tem financeiro.ver
    assert gerente["rows"][0]["precoNum"] == 25
    assert gerente["rows"][0]["unitHistory"][0]["pausedRevenue"] == 100


def test_user_level_financial_deny_override_is_respected(rt):
    rt.users.patch(4, permissoes={"v": 1, "deny": ["financeiro.ver"]})
    out = scope_payload(payload_fixture(), scope_for(rt, "gabi_gerente"))
    assert out["rows"][0]["precoNum"] == 0


def test_network_admin_without_financial_permission_gets_no_revenue(rt):
    rt.users.patch(2, permissoes={"v": 1, "deny": ["financeiro.ver"]})
    out = scope_payload(payload_fixture(), scope_for(rt, "ana_admin"))
    assert out["rows"][0]["networkSummary"] is None
    assert all(e["pausedRevenue"] == 0 for e in out["rows"][0]["networkHistory"] + out["rows"][0]["unitHistory"])
    assert all(r["precoNum"] == 0 for r in out["rows"] if r.get("status") == "Pausado")


def test_payload_with_ids_requires_matching_id_even_when_name_matches():
    rt = make_runtime(allow_name_match=False)
    payload = payload_fixture()
    for r in payload["rows"]:                                                      # injeta IDs oficiais
        r["restaurantId"] = {"Ital - Loja A": "1001", "Ital - Loja B": "1002", "Green - Loja C": "1003"}.get(r["loja"], "9999")
    payload["rows"].append({"loja": "Ital - Loja A", "restaurantId": "1002", "item": "Impostor", "status": "Pausado"})   # nome de A, ID de B
    out = scope_payload(payload, scope_for(rt, "fabio_func"))
    kept = [r for r in out["rows"] if r.get("item")]
    assert {r["restaurantId"] for r in kept} == {"1001"}
    assert all(r.get("item") != "Impostor" for r in out["rows"])


def test_rows_without_ids_are_dropped_when_name_match_is_off():
    rt = make_runtime(allow_name_match=False)
    out = scope_payload(payload_fixture(), scope_for(rt, "gabi_gerente"))
    assert not labels(out) and out["totalRows"] == 0 and "Loja" not in text(out)
    admin = scope_payload(payload_fixture(), scope_for(rt, "matheus_leme"))
    assert len(admin["rows"]) == len(payload_fixture()["rows"])


def test_registry_not_ready_without_official_id_type_fails_closed():
    rt = make_runtime(official_id_type=None)
    assert rt.registry().ready is False
    assert scope_for(rt, "gabi_gerente").empty
    assert scope_for(rt, "matheus_leme").network_wide


def test_units_without_confirmed_identity_are_not_authorized_at_all():
    rt = make_runtime(units=make_units(confirmed=False))
    assert scope_for(rt, "fran_franqueado").empty
    assert scope_for(rt, "fran_franqueado").unit_ids == frozenset()


def test_ambiguous_name_between_two_units_blocks_name_match():
    units = make_units()
    units[1]["nome_operacional"] = "Ital - Loja A"                                 # homônima
    rt = make_runtime(units=units)
    out = scope_payload(payload_fixture(), scope_for(rt, "gabi_gerente"))
    assert not labels(out) and "Loja" not in text(out)
    assert any(b["motivo"] == "nome_ambiguo_entre_unidades" for b in rt.registry().blocked)


def test_duplicate_official_id_blocks_both_units():
    units = make_units()
    units[1]["id_oficial"] = "1001"
    rt = make_runtime(units=units)
    assert 10 not in rt.registry().valid_ids and 20 not in rt.registry().valid_ids


def test_rename_does_not_grant_access_to_a_homonymous_new_store_when_ids_are_used():
    rt = make_runtime(allow_name_match=False)
    payload = payload_fixture()
    payload["rows"].append({"loja": "Ital - Loja A", "restaurantId": "7777", "item": "Homonima", "status": "Ativo"})
    for r in payload["rows"][:-1]:
        r["restaurantId"] = "1001" if r["loja"] == "Ital - Loja A" else "9999"
    out = scope_payload(payload, scope_for(rt, "fabio_func"))
    assert all(r.get("item") != "Homonima" for r in out["rows"])


def test_summary_and_chunk_are_scoped_like_the_payload(rt):
    meta = payload_fixture()["rows"][0]
    summary = {k: meta[k] for k in ("networkSummary", "networkHistory", "unitStats", "unitHistory", "dataShift")}
    out = scope_summary({"hasData": True, **summary}, scope_for(rt, "fabio_func"))
    blob = text(out)
    for marker in OTHER_STORE_MARKERS:
        assert marker not in blob
    assert out["networkSummary"] is None and out["networkHistory"] == []
    assert all(e["pausedRevenue"] == 0 for e in out["unitHistory"])
    cube = scope_chunk(clone(meta["catalogCube"]), scope_for(rt, "fran_franqueado"))
    assert cube["stores"] == ["Ital - Loja A", "Ital - Loja B"]
    assert len(cube["records"]) == 2 and all(r[0] in (0, 1) for r in cube["records"])
    full = scope_chunk(clone(meta["catalogCube"]), scope_for(rt, "matheus_leme"))
    assert len(full["stores"]) == 5


def test_scope_is_computed_from_the_database_every_time(rt):
    before = labels(scope_payload(payload_fixture(), scope_for(rt, "fabio_func")))
    rt.users.patch(5, id_unidades=[20])
    after = labels(scope_payload(payload_fixture(), scope_for(rt, "fabio_func")))
    assert before == {"Ital - Loja A"} and after == {"Ital - Loja B"}


def test_resolver_label_memo_does_not_leak_between_scopes(rt):
    r1, r2 = Resolver(scope_for(rt, "fabio_func")), Resolver(scope_for(rt, "fran_franqueado", selected=20))
    assert r1.keep_label("Ital - Loja A") and not r1.keep_label("Ital - Loja B")
    assert r2.keep_label("Ital - Loja B") and not r2.keep_label("Ital - Loja A")
