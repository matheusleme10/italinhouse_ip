"""Regressão — conferência por leitura posterior de preço/status (homologação do Catalog).

Caso real reportado na homologação: `PATCH items/status` → HTTP 200 em 42 ms, pedido UNAVAILABLE na raiz e em DEFAULT,
WHITELABEL e INDOOR; a verificação disse `matched: false` (5 leituras, 1822 ms) e uma consulta posterior mostrou raiz
UNAVAILABLE e `contextModifiers` só com DEFAULT UNAVAILABLE. Causa: o validador exigia modificador explícito em TODOS os
contextos, mas (1) contexto sem modificador herda a raiz (guia "Gerenciar disponibilidade") e (2) o catálogo de teste só tem
DEFAULT, então a API não guarda modificador de WHITELABEL/INDOOR. Aqui o iFood simulado se comporta como a API real
(`CatalogStore(catalog_contexts=("DEFAULT",))`); nada toca a rede, o Blob ou o banco.

O limite de homologação (2 s) NÃO é ampliado em nenhum teste e nenhum resultado é forçado: os casos de falha de verdade
(valor que não bate, propagação lenta) continuam reportando falha.
"""
import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest
from ifood_support import (BASE_CAT, CATALOG, CATEGORY, SECRET, TEST_MERCHANT, TOKEN, CatalogStore, FakeClock, FakeIFood, MemoryStore,
                           make_runtime)

from backend.ifood_api import propagation as prop
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.homologation import Homologation, WriteContext, diff_item
from backend.ifood_api import catalog_model as model

CTX = WriteContext(actor="user:1", confirmation=TEST_MERCHANT)
ALL_CONTEXTS = ["DEFAULT", "WHITELABEL", "INDOOR"]
TWO_GROUPS = {"optionGroups": [
    {"name": "Ponto da carne", "type": "SPECIFICATION", "min": 1, "max": 1, "options": [{"name": "Ao ponto", "price": 0}, {"name": "Bem passado", "price": 0}]},
    {"name": "Adicionais", "type": "INGREDIENTS", "min": 0, "max": 3, "options": [{"name": "Bacon", "price": 4.5}, {"name": "Ovo", "price": 2.5}]},
]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("Teste tentou usar a rede real.")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    rt_mod.set_runtime(None)
    yield
    rt_mod.set_runtime(None)


def run(coro):
    return asyncio.run(coro)


def env_of(*, catalog_contexts=("DEFAULT",), lag=0, stage="preview", catalogs_route=True):
    fake = FakeIFood()
    cat = CatalogStore(fake, lag=lag, catalog_contexts=catalog_contexts if catalogs_route else None)
    if not catalogs_route and catalog_contexts is not None:
        cat.catalog_contexts = tuple(catalog_contexts)            # comportamento real da API, mas SEM a rota de catálogos (leitura falha)
    seen: list[str] = []

    def handler(request):
        seen.append(f"{request.method} {request.url.path}")
        return fake(request)

    rt, _ = make_runtime(handler, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    clock = FakeClock()
    store = MemoryStore()
    audit = AuditTrail(lambda: store, wall_clock=lambda: 1_700_000_000.0)
    svc = Homologation(rt.settings, rt.api, rt.reader, audit, stage=lambda: stage, sleep=clock.sleep, clock=clock)
    return SimpleNamespace(svc=svc, fake=fake, cat=cat, clock=clock, store=store, seen=seen)


def item_data(**extra):
    return {"categoryId": CATEGORY, "name": "Hambúrguer Clássico", "description": "Pão, carne e queijo", "price": 25.9, **extra}


def create(env, **extra):
    return run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(**extra)))


def contexts(status=None, price=None, names=ALL_CONTEXTS):
    return [{"context": c, **({"status": status} if status else {}), **({"price": price} if price is not None else {})} for c in names]


def slow_reads(env, seconds):
    """Cada GET flat custa `seconds` no relógio simulado (emula a latência real de leitura)."""
    inner = env.cat._flat

    def handler(call, match):
        env.clock.now += seconds
        return inner(call, match)
    env.fake.patterns.insert(0, ("GET", re.compile(rf"{re.escape(BASE_CAT)}/items/([0-9a-f\-]{{36}})/flat"), handler))


# ====================================================================== caso reportado
def test_reported_case_root_and_three_contexts_unavailable_is_confirmed_in_the_real_format():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id,
                                      {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE"), "verify": {"catalogId": CATALOG}}))
    assert out["sent"]["status"] == "UNAVAILABLE" and [e["catalogContext"] for e in out["sent"]["statusByCatalog"]] == ALL_CONTEXTS

    stored = env.cat.items[item_id]["item"]                        # formato real: raiz UNAVAILABLE + modificador só de DEFAULT
    assert stored["status"] == "UNAVAILABLE"
    assert [(m["catalogContext"], m["status"]) for m in stored["contextModifiers"]] == [("DEFAULT", "UNAVAILABLE")]
    assert "price" not in stored["contextModifiers"][0]

    verification = out["verification"]
    assert verification["confirmed"] is True and verification["matched"] is True
    assert verification["verdict"] == "confirmed_within_limit" and verification["withinLimit"] is True and verification["attempts"] == 1
    assert verification["contexts"]["catalogContexts"] == ["DEFAULT"] and verification["contexts"]["catalogKnown"] is True
    assert verification["contexts"]["checked"] == ["DEFAULT"] and verification["contexts"]["notApplicable"] == ["WHITELABEL", "INDOOR"]
    by_scope = {c["scope"]: c for c in verification["checks"]}
    assert by_scope["root"]["ok"] is True and by_scope["DEFAULT"]["ok"] is True and by_scope["DEFAULT"]["source"] == "modifier"
    assert by_scope["WHITELABEL"]["skipped"] == "not_applicable" and by_scope["INDOOR"]["skipped"] == "not_applicable"


def test_without_knowing_the_catalog_contexts_the_missing_modifiers_are_inherited_from_the_root():
    """Segunda causa independente: mesmo sem a lista de contextos do catálogo, contexto sem modificador herda a raiz."""
    env = env_of(catalogs_route=False)                              # GET catalogs falha: contextos do catálogo desconhecidos
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE")}))
    verification = out["verification"]
    assert verification["contexts"]["catalogKnown"] is False and verification["contexts"]["notApplicable"] == []
    assert verification["confirmed"] is True and verification["verdict"] == "confirmed_within_limit"
    by_scope = {c["scope"]: c for c in verification["checks"]}
    assert by_scope["DEFAULT"]["source"] == "modifier"
    assert by_scope["WHITELABEL"]["source"] == "inherited" and by_scope["INDOOR"]["source"] == "inherited"
    assert all(c["ok"] is True for c in verification["checks"])


def test_the_reported_timing_is_not_called_out_of_limit_and_the_five_parts_are_separate():
    """5 leituras, 1822 ms: não confirmado NÃO é o mesmo que 'confirmado fora do limite'; cada parte tem o seu campo."""
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    slow_reads(env, 0.0444)                                          # 5 leituras * 44,4 ms + 4 esperas de 400 ms = 1822 ms
    env.fake.patterns.insert(0, ("PATCH", re.compile(rf"{re.escape(BASE_CAT)}/items/status"), lambda call, _m: httpx.Response(200, json=call.body)))
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE"}))      # 200, mas o iFood não aplica
    verification = out["verification"]
    assert verification["accepted"]["ok"] is True and verification["accepted"]["httpStatus"] == 200                   # (1) aceita
    assert verification["confirmed"] is False and verification["verdict"] == "not_confirmed"                           # (2) NÃO confirmada
    assert verification["propagationMs"] is None                                                                      # (3) sem tempo de propagação
    assert verification["attempts"] == 5 and verification["windowMs"] == 1822 and verification["limitMs"] == 2000      # (4) janela dentro do limite
    assert verification["windowMs"] < verification["limitMs"] and verification["withinLimit"] is False                 # não "passou" de 2 s
    assert verification["contexts"]["requested"] == []                                                                # (5) só raiz
    assert verification["differences"] == ["root.status"]
    assert verification["checks"][0]["expected"] == "UNAVAILABLE" and verification["checks"][0]["observed"] == "AVAILABLE"


# ====================================================================== propagação real (nada é mascarado)
def test_slow_propagation_inside_the_window_is_confirmed_with_its_real_time():
    env = env_of(lag=2)
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE"}))
    verification = out["verification"]
    assert verification["verdict"] == "confirmed_within_limit" and verification["attempts"] == 3 and verification["propagationMs"] == 800
    assert verification["lateRead"] is False and env.clock.sleeps == [0.4, 0.4]
    assert [(e["attempt"], e["matched"]) for e in verification["attemptsLog"]] == [(1, False), (2, False), (3, True)]


def test_confirmation_only_after_the_limit_is_reported_as_over_the_limit_never_as_within():
    env = env_of(lag=6)                                              # 6 leituras (até 2,0 s) ainda mostram o valor antigo
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE"}))
    verification = out["verification"]
    assert verification["verdict"] == "confirmed_over_limit" and verification["confirmed"] is True
    assert verification["withinLimit"] is False and verification["withinBudget"] is False and verification["limitMs"] == 2000
    assert verification["propagationMs"] > 2000 and verification["lateRead"] is True and verification["attempts"] == 6
    assert verification["attemptsLog"][-1]["afterWindow"] is True and verification["attemptsLog"][-1]["matched"] is True
    assert all(e["afterWindow"] is False for e in verification["attemptsLog"][:-1])


def test_a_value_that_never_applies_stays_a_failure_after_the_diagnostic_read():
    env = env_of(lag=50)
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"price": 40}))
    verification = out["verification"]
    assert verification["verdict"] == "not_confirmed" and verification["confirmed"] is False and verification["withinLimit"] is False
    assert verification["lateRead"] is True and verification["readings"] == verification["attempts"] + 1
    assert sum(env.clock.sleeps[:-1]) <= 2.0 + 1e-6                  # a janela de conferência continua sendo de 2 s
    assert verification["windowMs"] <= 2000 and verification["limitMs"] == 2000
    assert verification["differences"] == ["root.price"]


def test_unreadable_item_is_unknown_not_success():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/items/status", httpx.Response(200, json={}))
    fake.on("GET", f"{BASE_CAT}/items/aaaaaaaa-0000-4000-8000-000000000001/flat", httpx.Response(404, json={"code": "NotFound", "message": "x"}))
    rt, _ = make_runtime(fake, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    clock = FakeClock()
    svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: MemoryStore()), stage=lambda: "preview", sleep=clock.sleep, clock=clock)
    out = run(svc.set_item_status(CTX, TEST_MERCHANT, "aaaaaaaa-0000-4000-8000-000000000001", {"status": "UNAVAILABLE"}))
    verification = out["verification"]
    assert verification["verdict"] == "unreadable" and verification["confirmed"] is None and verification["error"] == "not_found"
    assert verification["accepted"]["ok"] is True and verification["withinLimit"] is False
    assert verification["attemptsLog"][0]["ok"] is False and verification["attemptsLog"][0]["httpStatus"] == 404


# ====================================================================== preço, reativação e adicionais
def test_price_by_context_uses_inheritance_and_ignores_contexts_outside_the_catalog():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id,
                                     {"price": "31,5", "contexts": contexts(price=31.5), "verify": {"catalogId": CATALOG}}))
    verification = out["verification"]
    assert verification["confirmed"] is True and verification["verdict"] == "confirmed_within_limit"
    assert verification["contexts"]["notApplicable"] == ["WHITELABEL", "INDOOR"]
    stored = env.cat.items[item_id]["item"]
    assert stored["price"] == {"value": 31.5} and [m["catalogContext"] for m in stored["contextModifiers"]] == ["DEFAULT"]
    # sem modificador de preço no contexto, vale o preço da raiz (herança) — e a conferência concorda:
    only_status = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "DEFAULT", "status": "AVAILABLE"}]}))
    assert only_status["verification"]["confirmed"] is True
    again = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "DEFAULT", "price": 31.5}]}))
    assert again["verification"]["confirmed"] is True and again["verification"]["checks"][0]["source"] == "modifier"


def test_context_price_that_differs_from_the_root_is_a_real_mismatch():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "DEFAULT", "price": 30}]}))
    env.cat.items[item_id]["item"]["contextModifiers"][0]["price"] = {"value": 99}      # o iFood devolve outro preço no canal
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"price": 50, "contexts": [{"context": "DEFAULT", "price": 50}]}))
    assert out["verification"]["confirmed"] is True                  # o PATCH sobrescreveu o 99: agora bate
    env.fake.patterns.insert(0, ("PATCH", re.compile(rf"{re.escape(BASE_CAT)}/items/price"), lambda call, _m: httpx.Response(200, json=call.body)))
    ignored = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "DEFAULT", "price": 77}]}))
    assert ignored["verification"]["confirmed"] is False and ignored["verification"]["differences"] == ["DEFAULT.price"]
    assert ignored["verification"]["checks"][0]["observed"] == 50.0 and ignored["verification"]["checks"][0]["expected"] == 77.0


def test_reactivation_is_verified_and_a_channel_that_keeps_its_own_status_is_called_out():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE")}))
    stored = env.cat.items[item_id]["item"]
    assert stored["status"] == "UNAVAILABLE" and stored["contextModifiers"][0]["status"] == "UNAVAILABLE"
    root_only = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "AVAILABLE"}))
    verification = root_only["verification"]
    assert verification["confirmed"] is True and verification["checks"][0]["scope"] == "root"        # a RAIZ confirmou...
    assert any("DEFAULT" in note and "UNAVAILABLE" in note for note in verification["notes"])         # ...mas o canal DEFAULT continua pausado
    full = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "AVAILABLE", "contexts": contexts("AVAILABLE")}))
    assert full["verification"]["confirmed"] is True and full["verification"]["notes"] == []
    assert env.cat.items[item_id]["item"]["contextModifiers"][0]["status"] == "AVAILABLE"


def _option_ids(env, item_id):
    options = env.cat.items[item_id]["options"]
    return [o["id"] for o in options]


def test_add_on_status_and_price_are_verified_by_reading_the_item_back():
    env = env_of()
    created = create(env, **TWO_GROUPS)
    item_id = created["ids"]["itemId"]
    option_id = _option_ids(env, item_id)[2]                          # "Bacon"
    paused = run(env.svc.set_option_status(CTX, TEST_MERCHANT, option_id,
                                           {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE"), "verify": {"itemId": item_id, "catalogId": CATALOG}}))
    verification = paused["verification"]
    assert verification["confirmed"] is True and verification["contexts"]["notApplicable"] == ["WHITELABEL", "INDOOR"]
    option = next(o for o in env.cat.items[item_id]["options"] if o["id"] == option_id)
    assert option["status"] == "UNAVAILABLE" and [m["catalogContext"] for m in option["contextModifiers"]] == ["DEFAULT"]

    repriced = run(env.svc.set_option_price(CTX, TEST_MERCHANT, option_id, {"price": "5,5", "verify": {"itemId": item_id}}))
    assert repriced["verification"]["confirmed"] is True and repriced["verification"]["checks"][0]["observed"] == 5.5

    back = run(env.svc.set_option_status(CTX, TEST_MERCHANT, option_id, {"status": "AVAILABLE", "verify": {"itemId": item_id}}))
    assert back["verification"]["confirmed"] is True
    assert next(o for o in env.cat.items[item_id]["options"] if o["id"] == option_id)["status"] == "AVAILABLE"


def test_add_on_without_the_item_is_sent_but_declared_not_verified_and_a_missing_option_is_a_failure():
    env = env_of()
    item_id = create(env, **TWO_GROUPS)["ids"]["itemId"]
    option_id = _option_ids(env, item_id)[2]
    no_item = run(env.svc.set_option_status(CTX, TEST_MERCHANT, option_id, {"status": "UNAVAILABLE"}))
    assert no_item["verification"]["verdict"] == "not_verified" and no_item["verification"]["reason"] == "item_not_informed"
    assert no_item["verification"]["accepted"]["ok"] is True and no_item["verification"]["confirmed"] is None
    assert env.cat.items[item_id]["options"][2]["status"] == "UNAVAILABLE"
    other_item = create(env)["ids"]["itemId"]                         # item que não contém a opção
    wrong = run(env.svc.set_option_status(CTX, TEST_MERCHANT, option_id, {"status": "AVAILABLE", "verify": {"itemId": other_item}}))
    assert wrong["verification"]["confirmed"] is False and wrong["verification"]["checks"][0]["field"] == "presence"
    bad_hint = run(env.svc.set_option_status(CTX, TEST_MERCHANT, option_id, {"status": "AVAILABLE", "verify": {"itemId": "../x"}}))
    assert bad_hint["verification"]["verdict"] == "not_verified"      # dica inválida é ignorada, nunca vai para um caminho


def test_item_created_with_contexts_the_catalog_does_not_have_is_confirmed_for_the_applicable_ones():
    env = env_of()
    out = create(env, contexts=[{"context": c, "price": 25.9 + i} for i, c in enumerate(ALL_CONTEXTS)])
    verification = out["verification"]
    assert verification["confirmed"] is True and verification["contexts"]["notApplicable"] == ["WHITELABEL", "INDOOR"]
    stored = env.cat.items[out["ids"]["itemId"]]["item"]
    assert [m["catalogContext"] for m in stored["contextModifiers"]] == ["DEFAULT"]
    assert diff_item(out["sent"], env.cat.items[out["ids"]["itemId"]], {"DEFAULT"}) == []
    assert "contextModifiers.WHITELABEL.price" in diff_item(out["sent"], env.cat.items[out["ids"]["itemId"]])      # sem a lista do catálogo, seria cobrado


# ====================================================================== registro de cada leitura, auditoria e segredos
def test_every_reading_is_logged_audited_and_free_of_credentials(capsys):
    env = env_of(lag=2)
    item_id = create(env)["ids"]["itemId"]
    capsys.readouterr()
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE")}))
    verification = out["verification"]
    log = verification["attemptsLog"]
    assert [e["attempt"] for e in log] == [1, 2, 3] and all({"startMs", "atMs", "readMs", "afterWindow"} <= set(e) for e in log)
    assert log[0]["observed"]["status"] == "AVAILABLE" and log[-1]["observed"]["status"] == "UNAVAILABLE"
    assert log[-1]["observed"]["contextModifiers"] == [{"catalogContext": "DEFAULT", "status": "UNAVAILABLE"}]
    assert log[0]["checks"][0]["observed"] == "AVAILABLE" and log[-1]["checks"][0]["ok"] is True
    blob = json.dumps(out, ensure_ascii=False)
    assert TOKEN not in blob and SECRET not in blob and "Bearer" not in blob and "Authorization" not in blob.title()

    (stored,) = [json.loads(raw) for path, raw in env.store.objects.items() if json.loads(raw)["opId"] == out["operation"]["opId"]]
    assert stored["verification"]["verdict"] == "confirmed_within_limit" and len(stored["verification"]["attemptsLog"]) == 3
    assert stored["verification"]["accepted"]["httpStatus"] == 200 and out["verification"]["auditPersisted"] is True
    assert TOKEN not in json.dumps(stored) and SECRET not in json.dumps(stored)
    stdout = capsys.readouterr().out
    verified = [json.loads(line) for line in stdout.splitlines() if line.startswith("{") and '"phase": "verified"' in line]
    assert len(verified) == 1 and verified[0]["verdict"] == "confirmed_within_limit" and verified[0]["propagationMs"] == 800
    assert TOKEN not in stdout and SECRET not in stdout


def test_audit_storage_failure_never_breaks_the_verification():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    env.store.fail = True
    out = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE"}))
    assert out["verification"]["confirmed"] is True and out["verification"]["auditPersisted"] is False


# ====================================================================== travas preservadas
def test_verify_hints_never_reach_the_ifood_and_the_guards_still_run_first():
    env = env_of()
    item_id = create(env)["ids"]["itemId"]
    run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE"), "verify": {"catalogId": CATALOG, "itemId": item_id}}))
    patch = [c for c in env.fake.writes() if c.method == "PATCH"][-1]
    assert set(patch.body) == {"itemId", "status", "statusByCatalog"} and "verify" not in json.dumps(patch.body)
    assert set(env.seen) <= {f"PUT {BASE_CAT}/items", f"PATCH {BASE_CAT}/items/status", f"GET {BASE_CAT}/items/{item_id}/flat", f"GET {BASE_CAT}/catalogs",
                              "POST /authentication/v1.0/oauth/token"}

    blocked = env_of(stage="production")                                # produção: nada sai, nem a leitura de catálogos
    with pytest.raises(IFoodError) as exc:
        run(blocked.svc.set_item_status(CTX, TEST_MERCHANT, "aaaaaaaa-0000-4000-8000-000000000001",
                                        {"status": "UNAVAILABLE", "contexts": contexts("UNAVAILABLE")}))
    assert exc.value.kind == "not_allowed" and blocked.fake.calls == [] and blocked.seen == []
    unconfirmed = env_of()
    with pytest.raises(IFoodError) as exc:
        run(unconfirmed.svc.set_option_status(WriteContext(actor="u", confirmation=None), TEST_MERCHANT, "cccccccc-0000-4000-8000-000000000001",
                                              {"status": "UNAVAILABLE", "verify": {"itemId": "aaaaaaaa-0000-4000-8000-000000000001"}}))
    assert exc.value.kind == "not_allowed" and unconfirmed.fake.calls == []


# ====================================================================== módulo puro (formato real do iFood)
REAL_FLAT_ITEM = {                                               # estrutura devolvida por GET items/{id}/flat (OpenAPI do Catalog)
    "id": "aaaaaaaa-0000-4000-8000-000000000001", "status": "UNAVAILABLE", "price": {"value": 25.9}, "externalCode": "HML-1", "productId": "p1",
    "contextModifiers": [{"catalogContext": "DEFAULT", "status": "UNAVAILABLE", "itemContextId": "ctx-default-0001"}],
}


def test_effective_value_inherits_the_root_unless_the_modifier_carries_the_field():
    assert prop.resolve(REAL_FLAT_ITEM, "status") == {"value": "UNAVAILABLE", "source": "root"}
    assert prop.resolve(REAL_FLAT_ITEM, "status", "DEFAULT") == {"value": "UNAVAILABLE", "source": "modifier"}
    assert prop.resolve(REAL_FLAT_ITEM, "status", "WHITELABEL") == {"value": "UNAVAILABLE", "source": "inherited"}
    assert prop.resolve(REAL_FLAT_ITEM, "price", "DEFAULT") == {"value": 25.9, "source": "inherited"}        # modificador sem `price` herda o da raiz
    assert prop.resolve({"status": "available", "contextModifiers": [{"catalogContext": "indoor", "status": "unavailable"}]}, "status", "INDOOR")["value"] == "UNAVAILABLE"
    assert prop.resolve({}, "price", "INDOOR") == {"value": None, "source": "inherited"}


def test_evaluation_checks_only_applicable_contexts_and_reports_what_it_skipped():
    expected = prop.expectations({"status": "UNAVAILABLE", "statusByCatalog": [{"status": "UNAVAILABLE", "catalogContext": c} for c in ALL_CONTEXTS]}, "status")
    full = prop.evaluate(REAL_FLAT_ITEM, expected, None)
    assert full["ok"] is True and [c["source"] for c in full["checks"]] == ["root", "modifier", "inherited", "inherited"]
    scoped = prop.evaluate(REAL_FLAT_ITEM, expected, {"DEFAULT"})
    assert scoped["ok"] is True and [c.get("skipped") for c in scoped["checks"]] == [None, None, "not_applicable", "not_applicable"]
    wrong = prop.evaluate({**REAL_FLAT_ITEM, "status": "AVAILABLE", "contextModifiers": []}, expected, {"DEFAULT"})
    assert wrong["ok"] is False and [c["ok"] for c in wrong["checks"] if c["ok"] is not None] == [False, False]
    nothing = prop.evaluate(REAL_FLAT_ITEM, [{"context": "INDOOR", "field": "status", "expected": "UNAVAILABLE"}], {"DEFAULT"})
    assert nothing["ok"] is None
    assert prop.expectations({"itemId": "x", "priceByCatalog": [{"value": 31.0, "catalogContext": "INDOOR"}], "price": {"value": 30}}, "price") == [
        {"context": None, "field": "price", "expected": 30.0}, {"context": "INDOOR", "field": "price", "expected": 31.0}]


def test_catalog_contexts_parsing_and_observation():
    catalogs = [{"catalogId": "c1", "context": ["DEFAULT"]}, {"catalogId": "c2", "context": ["INDOOR", "WHITELABEL"]}, {"catalogId": "c3", "catalogContext": "default"}]
    assert prop.catalog_contexts(catalogs, "c2")["contexts"] == ["INDOOR", "WHITELABEL"]
    assert prop.catalog_contexts(catalogs, None)["contexts"] == ["DEFAULT", "INDOOR", "WHITELABEL"] and prop.catalog_contexts(catalogs, None)["catalogId"] is None
    assert prop.catalog_contexts(catalogs, "c3")["contexts"] == ["DEFAULT"]
    missing = prop.catalog_contexts(catalogs, "nope")
    assert missing["known"] is False and missing["reason"] == "catalog_not_found"
    assert prop.catalog_contexts([], None)["known"] is False
    assert prop.observe(REAL_FLAT_ITEM) == {"id": REAL_FLAT_ITEM["id"], "status": "UNAVAILABLE", "price": {"value": 25.9},
                                            "contextModifiers": [{"catalogContext": "DEFAULT", "status": "UNAVAILABLE"}]}
    assert prop.observe(None) is None and prop.observe("x") is None


def test_models_unchanged_and_hint_keys_are_not_part_of_the_ifood_contract():
    body = model.item_status_body("aaaaaaaa-0000-4000-8000-000000000001", {"status": "UNAVAILABLE", "verify": {"catalogId": "x"}})
    assert body == {"itemId": "aaaaaaaa-0000-4000-8000-000000000001", "statusByCatalog": [], "status": "UNAVAILABLE"}
