"""Etapa 2 — escritas de HOMOLOGAÇÃO do Catalog (e critérios de escrita do Merchant).

Cobre: travas de segurança (produção/estágio/flag/loja de teste/confirmação), validação local dos payloads (limites do
checklist oficial), formato dos corpos, verificação de propagação (<= 2 s), cenários de erro, retries, auditoria, ausência
de segredos e as rotas administrativas. Tudo offline e fictício: nenhum teste toca o iFood, o Blob ou o banco.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from ifood_support import (BASE_CAT, CATALOG, CATEGORY, CID, OTHER_MERCHANT, SECRET, TEST_MERCHANT, TOKEN, CatalogStore, FakeClock,
                           FakeIFood, MemoryStore, make_runtime)

import backend.main as main_module
from backend.ifood_api import catalog_model as model
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.config import IFoodConfigError, load_settings
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.homologation import CONFIRM_HEADER, SCENARIOS, Homologation, WriteContext, diff_item

ITEM = "aaaaaaaa-0000-4000-8000-000000000001"
OPTION = "cccccccc-0000-4000-8000-000000000001"
MERCHANT_BASE = f"/merchant/v1.0/merchants/{TEST_MERCHANT}"
CTX = WriteContext(actor="user:1", confirmation=TEST_MERCHANT)
WALL = 1_700_000_000.0                                        # 2023-11-14T22:13:20Z
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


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


def fields_of(fn, *args, **kwargs) -> dict:
    with pytest.raises(IFoodError) as exc:
        fn(*args, **kwargs)
    assert exc.value.kind == "validation"
    return exc.value.fields or {}


def events(capsys, name="ifood_write_audit") -> list[dict]:
    rows = []
    for line in capsys.readouterr().out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("event") == name:
            rows.append(row)
    return rows


def build(fake=None, *, stage="preview", writes=True, test_merchant=TEST_MERCHANT, store=None, wall=lambda: WALL, **settings):
    """Serviço de homologação com tudo falso: iFood (FakeIFood), relógio, armazenamento da auditoria."""
    fake = fake if fake is not None else FakeIFood()
    seen: list[str] = []                                      # TODA requisição que chegaria à rede (inclui o token OAuth)

    def handler(request):
        seen.append(f"{request.method} {request.url.path}")
        return fake(request)

    rt, sleeps = make_runtime(handler, writes_enabled=writes, test_merchant_id=test_merchant, **settings)
    clock = FakeClock()
    store = store if store is not None else MemoryStore()
    audit = AuditTrail(lambda: store, wall_clock=wall)
    svc = Homologation(rt.settings, rt.api, rt.reader, audit, stage=lambda: stage, sleep=clock.sleep, clock=clock)
    return SimpleNamespace(svc=svc, fake=fake, store=store, clock=clock, sleeps=sleeps, seen=seen, audit=audit, rt=rt)


def catalog_env(lag=0, **kwargs):
    fake = FakeIFood()
    cat = CatalogStore(fake, lag=lag)
    env = build(fake, **kwargs)
    env.cat = cat
    return env


def item_data(**extra):
    return {"categoryId": CATEGORY, "name": "Hambúrguer Clássico", "description": "Pão, carne e queijo", "price": 25.9, **extra}


TWO_GROUPS = {
    "optionGroups": [
        {"name": "Ponto da carne", "type": "SPECIFICATION", "min": 1, "max": 1,
         "options": [{"name": "Mal passado", "price": 0}, {"name": "Ao ponto", "price": 0}, {"name": "Bem passado", "price": 0}]},
        {"name": "Adicionais", "type": "INGREDIENTS", "min": 0, "max": 3,
         "options": [{"name": "Bacon", "price": 4.5}, {"name": "Queijo extra", "price": "3,00"}, {"name": "Ovo", "price": 2.5}]},
    ]
}


# ====================================================================== configuração
def test_writes_are_off_by_default_and_test_merchant_is_validated():
    assert load_settings({}).writes_enabled is False
    assert load_settings({"IFOOD_WRITES_ENABLED": "true"}).writes_enabled is True
    assert load_settings({"IFOOD_WRITES_ENABLED": "0"}).writes_enabled is False
    assert load_settings({"IFOOD_TEST_MERCHANT_ID": TEST_MERCHANT.upper()}).test_merchant_id == TEST_MERCHANT
    with pytest.raises(IFoodConfigError):
        load_settings({"IFOOD_TEST_MERCHANT_ID": "nao-e-uuid"})


# ====================================================================== travas de segurança
WRITE_CALLS = {
    "category.create": lambda s, c, m: s.create_category(c, m, CATALOG, {"name": "X"}),
    "category.update": lambda s, c, m: s.update_category(c, m, CATALOG, CATEGORY, {"name": "Y"}),
    "item.upsert": lambda s, c, m: s.upsert_item(c, m, item_data()),
    "item.languages": lambda s, c, m: s.upsert_languages(c, m, {"categoryId": CATEGORY, "languages": [{"locale": "pt-BR", "name": "Café", "price": 5}]}),
    "item.price": lambda s, c, m: s.set_item_price(c, m, ITEM, {"price": 30}),
    "item.status": lambda s, c, m: s.set_item_status(c, m, ITEM, {"status": "UNAVAILABLE"}),
    "option.price": lambda s, c, m: s.set_option_price(c, m, OPTION, {"price": 2}),
    "option.status": lambda s, c, m: s.set_option_status(c, m, OPTION, {"status": "UNAVAILABLE"}),
    "batch.price": lambda s, c, m: s.batch_update(c, m, "price", {"entries": [{"externalCode": "SKU-1", "price": 9}]}),
    "batch.status": lambda s, c, m: s.batch_update(c, m, "status", {"entries": [{"externalCode": "SKU-1", "status": "AVAILABLE"}]}),
    "scenario": lambda s, c, m: s.run_scenario(c, m, "invalid_json", {}),
    "interruption.create": lambda s, c, m: s.create_interruption(
        c, m, {"description": "Pausa", "start": "2030-01-01T10:00:00Z", "end": "2030-01-01T12:00:00Z"}),
    "interruption.delete": lambda s, c, m: s.delete_interruption(c, m, "int-1"),
    "opening-hours": lambda s, c, m: s.put_opening_hours(c, m, {"shifts": [{"dayOfWeek": "MONDAY", "start": "09:00:00", "duration": 60}]}),
}

GUARD_CASES = {
    "producao": dict(stage="production"),
    "estagio_desconhecido": dict(stage=""),
    "estagio_invalido": dict(stage="staging"),
    "flag_desligada": dict(writes=False),
    "sem_loja_de_teste": dict(test_merchant=""),
    "outra_loja": dict(merchant=OTHER_MERCHANT, confirmation=OTHER_MERCHANT),
    "sem_confirmacao": dict(confirmation=None),
    "confirmacao_de_outra_loja": dict(confirmation=OTHER_MERCHANT),
    "confirmacao_em_branco": dict(confirmation="   "),
}


@pytest.mark.parametrize("write", list(WRITE_CALLS))
@pytest.mark.parametrize("case", list(GUARD_CASES))
def test_guard_blocks_every_write_before_any_network_call(write, case):
    """Cada escrita (as 14) é barrada em cada trava, sem sequer pedir token ao iFood nem gravar auditoria de operação."""
    spec = dict(GUARD_CASES[case])
    merchant = spec.pop("merchant", TEST_MERCHANT)
    confirmation = spec.pop("confirmation") if "confirmation" in spec else merchant
    env = build(**spec)
    with pytest.raises(IFoodError) as exc:
        run(WRITE_CALLS[write](env.svc, WriteContext("user:1", confirmation), merchant))
    assert exc.value.kind == "not_allowed" and exc.value.http_status == 403
    assert env.seen == [] and env.store.objects == {}


@pytest.mark.parametrize("write", list(WRITE_CALLS))
def test_guard_opens_only_when_every_condition_holds(write):
    """Contraprova da matriz acima: com tudo certo a MESMA chamada chega ao iFood (e só com a rota/URL esperada)."""
    fake = FakeIFood()
    for method, pattern in (("PUT", r".*"), ("POST", r".*"), ("PATCH", r".*"), ("DELETE", r".*")):
        fake.on_re(method, pattern, lambda c, m: httpx.Response(200, json={"batchId": "b-1"}))
    fake.on_re("GET", r".*", lambda c, m: httpx.Response(404, json={"code": "NotFound", "message": "n/d"}))
    env = build(fake)
    try:
        run(WRITE_CALLS[write](env.svc, CTX, TEST_MERCHANT))
    except IFoodError as error:
        assert error.kind != "not_allowed", error.message
    assert env.fake.writes(), "a escrita deveria ter chegado ao iFood"
    assert all(TEST_MERCHANT in c.path for c in env.fake.calls)               # só a loja de teste


def test_authorization_runs_before_body_validation_and_denials_are_audited(capsys):
    env = build()
    bad = WriteContext("user:9", None)
    with pytest.raises(IFoodError) as exc:                                    # corpo inválido E sem confirmação
        run(env.svc.create_category(bad, TEST_MERCHANT, CATALOG, {"name": "x" * 500}))
    assert exc.value.kind == "not_allowed"                                    # a negação vem primeiro
    rows = events(capsys)
    assert [r["phase"] for r in rows] == ["denied"]
    assert rows[0]["actor"] == "user:9" and rows[0]["action"] == "category.create" and rows[0]["reason"].startswith("not_allowed")
    assert env.seen == [] and env.store.objects == {}


def test_local_validation_failure_is_audited_and_never_sent(capsys):
    env = build()
    with pytest.raises(IFoodError) as exc:
        run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "x" * 101}))
    assert exc.value.kind == "validation" and "name" in exc.value.fields and exc.value.http_status == 422
    rows = events(capsys)
    assert [r["phase"] for r in rows] == ["denied"] and rows[0]["reason"].startswith("validation")
    assert env.seen == []


def test_invalid_merchant_id_is_a_validation_error_not_a_crash():
    env = build()
    with pytest.raises(IFoodError) as exc:
        run(env.svc.create_category(CTX, "nao-e-uuid", CATALOG, {"name": "X"}))
    assert exc.value.kind == "validation" and env.seen == []


def test_invalid_path_ids_never_reach_the_network():
    """Regressão: `_seg` já chegou a chamar a si mesmo; ids com barra/ponto precisam virar 422, não RecursionError."""
    env = build()
    for call in (lambda: env.svc.delete_interruption(CTX, TEST_MERCHANT, "../x"),
                 lambda: env.svc.create_category(CTX, TEST_MERCHANT, "a/b", {"name": "X"}),
                 lambda: env.svc.update_category(CTX, TEST_MERCHANT, CATALOG, "..", {"name": "X"})):
        with pytest.raises(IFoodError) as exc:
            run(call())
        assert exc.value.kind == "validation", exc.value.message
    assert env.seen == []
    with pytest.raises(IFoodError):
        run(env.svc.get_item(TEST_MERCHANT, "../../etc"))


def test_unknown_batch_kind_and_scenario_are_rejected_locally():
    env = build()
    with pytest.raises(IFoodError) as exc:
        run(env.svc.batch_update(CTX, TEST_MERCHANT, "delete", {"entries": [{"externalCode": "X"}]}))
    assert exc.value.kind == "validation"
    with pytest.raises(IFoodError) as exc:
        run(env.svc.run_scenario(CTX, TEST_MERCHANT, "drop_table", {}))
    assert exc.value.kind == "validation" and "scenario" in exc.value.fields
    assert env.seen == []


def test_guard_state_explains_each_blocker():
    def state(**kw):
        merchant = kw.pop("merchant", None)
        return build(**kw).svc.guard_state(merchant)

    ok = state(merchant=TEST_MERCHANT)
    assert ok["canWrite"] is True and ok["blockers"] == [] and ok["merchantIsTest"] is True and ok["confirmHeader"] == CONFIRM_HEADER
    prod = state(stage="production")
    assert prod["canWrite"] is False and any("produção" in b for b in prod["blockers"])
    assert state(stage="")["canWrite"] is False
    assert state(writes=False)["canWrite"] is False
    assert state(test_merchant="")["testMerchantConfigured"] is False
    other = state(merchant=OTHER_MERCHANT)
    assert other["canWrite"] is False and other["merchantIsTest"] is False


# ====================================================================== validadores (critérios de qualidade do checklist)
def test_title_and_description_limits():
    base = {"categoryId": CATEGORY, "price": 10}
    assert "name" in fields_of(model.item_payload, {**base, "name": "x" * 101})
    model.item_payload({**base, "name": "x" * 100})
    assert "description" in fields_of(model.item_payload, {**base, "name": "ok", "description": "d" * 501})
    model.item_payload({**base, "name": "ok", "description": "d" * 500})
    assert "name" in fields_of(model.item_payload, {**base, "name": "   "})
    assert "name" in fields_of(model.item_payload, {**base, "name": "linha\nquebrada"})
    assert "name" in fields_of(model.item_payload, {**base, "name": "controle\x07"})
    model.item_payload({**base, "name": "é" * 100})                      # 100 letras compostas depois de normalizar


@pytest.mark.parametrize("value", [0, -1, "abc", "1,999", True, float("nan"), float("inf"), 100000, "", None, [], {"v": 1}])
def test_invalid_prices_are_rejected(value):
    assert "price" in fields_of(model.item_payload, {"categoryId": CATEGORY, "name": "X", "price": value})


@pytest.mark.parametrize("value,expected", [(25.9, 25.9), ("25,90", 25.9), (1, 1.0), ("10.5", 10.5), (99999.99, 99999.99), (" 7 ", 7.0)])
def test_valid_prices_are_normalized(value, expected):
    payload, _ = model.item_payload({"categoryId": CATEGORY, "name": "X", "price": value})
    assert payload["item"]["price"] == {"value": expected}


def test_status_is_a_closed_enum_and_case_insensitive():
    base = {"categoryId": CATEGORY, "name": "X", "price": 1}
    assert model.item_payload({**base, "status": "unavailable"})[0]["item"]["status"] == "UNAVAILABLE"
    assert model.item_payload(base)[0]["item"]["status"] == "AVAILABLE"
    assert "status" in fields_of(model.item_payload, {**base, "status": "PAUSED"})


def test_accents_are_normalized_to_nfc_and_survive_utf8():
    payload, _ = model.item_payload({"categoryId": CATEGORY, "name": "Café Pão de açúcar", "description": "Señor",
                                     "price": 5})
    product = payload["products"][0]
    assert product["name"] == "Café Pão de açúcar" and product["description"] == "Señor"
    again = json.loads(json.dumps(payload, ensure_ascii=False).encode("utf-8").decode("utf-8"))
    assert again == payload


def test_category_id_must_be_a_uuid_v4():
    assert "categoryId" in fields_of(model.item_payload, {"categoryId": "abc", "name": "X", "price": 1})
    assert "categoryId" in fields_of(model.item_payload, {"name": "X", "price": 1})
    assert "categoryId" in fields_of(model.item_payload, {"categoryId": "11111111-2222-1333-8444-555555555555", "name": "X", "price": 1})


def test_external_code_is_generated_unique_or_validated():
    a, _ = model.item_payload({"categoryId": CATEGORY, "name": "X", "price": 1})
    b, _ = model.item_payload({"categoryId": CATEGORY, "name": "X", "price": 1})
    assert a["item"]["externalCode"] != b["item"]["externalCode"]
    assert "externalCode" in fields_of(model.item_payload, {"categoryId": CATEGORY, "name": "X", "price": 1, "externalCode": "tem espaço"})
    assert model.item_payload({"categoryId": CATEGORY, "name": "X", "price": 1, "externalCode": "MEU-COD_1.0"})[0]["item"]["externalCode"] == "MEU-COD_1.0"


def test_selection_limits_of_option_groups():
    ok = {"name": "G", "min": 1, "max": 2, "options": [{"name": "A", "price": 1}, {"name": "B", "price": 0}]}

    def data(group):
        return {"categoryId": CATEGORY, "name": "X", "price": 1, "optionGroups": [group]}

    model.item_payload(data(ok))
    assert "optionGroups[0].min" in fields_of(model.item_payload, data({**ok, "min": 3, "max": 2}))
    assert "optionGroups[0].min" in fields_of(model.item_payload, data({**ok, "min": 3, "max": 3}))          # mais que as opções
    assert "optionGroups[0].max" in fields_of(model.item_payload, data({**ok, "max": 0}))
    assert "optionGroups[0].max" in fields_of(model.item_payload, data({**ok, "max": 31}))
    assert "optionGroups[0].min" in fields_of(model.item_payload, data({**ok, "min": True}))
    assert "optionGroups[0].options" in fields_of(model.item_payload, data({**ok, "options": []}))
    assert "optionGroups[0].type" in fields_of(model.item_payload, data({**ok, "type": "FOO"}))
    assert "optionGroups[0].name" in fields_of(model.item_payload, data({**ok, "name": ""}))
    assert "optionGroups[0].options[0].price" in fields_of(model.item_payload, data({**ok, "options": [{"name": "A", "price": -1}]}))
    assert "optionGroups" in fields_of(model.item_payload, {"categoryId": CATEGORY, "name": "X", "price": 1, "optionGroups": [ok] * 11})
    model.item_payload(data({**ok, "options": [{"name": "Grátis", "price": 0}], "min": 0, "max": 1}))        # adicional grátis é válido


def test_item_payload_has_the_contract_shape_with_two_option_groups():
    payload, ids = model.item_payload(item_data(**TWO_GROUPS))
    assert set(payload) == {"item", "products", "optionGroups", "options"}
    item = payload["item"]
    assert {"id", "type", "categoryId", "status", "price", "externalCode", "index", "productId"} <= set(item)
    assert len(payload["optionGroups"]) == 2 and len(payload["options"]) == 6 and len(payload["products"]) == 7
    all_ids = [item["id"], *[p["id"] for p in payload["products"]], *[g["id"] for g in payload["optionGroups"]],
               *[o["id"] for o in payload["options"]]]
    assert all(model.is_uuid4(i) for i in all_ids) and len(set(all_ids)) == len(all_ids)
    for product in payload["products"]:
        assert {"id", "name", "externalCode", "serving", "industrialized"} <= set(product)
    for option in payload["options"]:
        assert {"id", "status", "index", "productId", "price", "fractions", "externalCode", "contextModifiers"} <= set(option)
    for group in payload["optionGroups"]:
        assert {"id", "name", "status", "externalCode", "index", "min", "max", "optionGroupType", "optionIds"} <= set(group)
    assert [(g["min"], g["max"]) for g in payload["optionGroups"]] == [(1, 1), (0, 3)]
    assert [g["optionGroupType"] for g in payload["optionGroups"]] == ["SPECIFICATION", "INGREDIENTS"]
    # limites de seleção também na relação produto -> grupo (onde o OpenAPI do iFood os lê)
    assert payload["products"][0]["optionGroups"] == [{"id": g["id"], "min": g["min"], "max": g["max"], "index": g["index"]}
                                                       for g in payload["optionGroups"]]
    options = {o["id"]: o for o in payload["options"]}
    assert all(set(g["optionIds"]) <= set(options) for g in payload["optionGroups"])
    assert [options[i]["price"]["value"] for i in payload["optionGroups"][1]["optionIds"]] == [4.5, 3.0, 2.5]
    product_ids = {p["id"] for p in payload["products"]}
    assert all(o["productId"] in product_ids for o in payload["options"]) and item["productId"] in product_ids
    assert ids["itemId"] == item["id"] and [g["name"] for g in ids["optionGroups"]] == ["Ponto da carne", "Adicionais"]


def test_context_modifiers_in_item_payload():
    base = {"categoryId": CATEGORY, "name": "X", "price": 20}
    payload, _ = model.item_payload({**base, "contexts": [{"context": "default", "price": 25.9},
                                                          {"context": "WHITELABEL", "price": 27.9, "status": "unavailable"},
                                                          {"context": "INDOOR", "status": "UNAVAILABLE"}]})
    mods = {m["catalogContext"]: m for m in payload["item"]["contextModifiers"]}
    assert mods["DEFAULT"] == {"catalogContext": "DEFAULT", "status": "AVAILABLE", "price": {"value": 25.9}}
    assert mods["WHITELABEL"]["status"] == "UNAVAILABLE" and "price" not in mods["INDOOR"]
    assert "contexts[0].context" in fields_of(model.item_payload, {**base, "contexts": [{"context": "TAKEAWAY", "price": 1}]})
    assert "contexts[1].context" in fields_of(model.item_payload, {**base, "contexts": [{"context": "DEFAULT", "price": 1},
                                                                                         {"context": "default", "price": 2}]})
    assert "contexts[0].price" in fields_of(model.item_payload, {**base, "contexts": [{"context": "DEFAULT"}]})
    assert "contexts[0].price" in fields_of(model.item_payload, {**base, "contexts": [{"context": "DEFAULT", "price": -5}]})
    assert "contextModifiers" not in model.item_payload(base)[0]["item"]


def test_category_bodies():
    body = model.category_create_body({"name": "Lanches Ç", "index": "2", "status": "unavailable"})
    assert model.is_uuid4(body["id"]) and body["template"] == "DEFAULT" and body["status"] == "UNAVAILABLE" and body["index"] == 2
    assert body["externalCode"].startswith("HML-CAT-")
    assert "name" in fields_of(model.category_create_body, {"name": ""})
    assert "name" in fields_of(model.category_create_body, {"name": "x" * 101})
    assert "index" in fields_of(model.category_create_body, {"name": "X", "index": 1000})
    assert model.category_update_body({"name": "Novo", "status": "available"}) == {"name": "Novo", "status": "AVAILABLE"}
    assert model.category_update_body({"index": 0}) == {"index": 0}
    assert "name" in fields_of(model.category_update_body, {})
    assert "status" in fields_of(model.category_update_body, {"status": "PAUSED"})
    assert "corpo" in fields_of(model.category_create_body, ["não é objeto"])


def test_price_and_status_bodies():
    assert model.item_price_body(ITEM, {"price": 30}) == {"itemId": ITEM, "priceByCatalog": [], "price": {"value": 30.0}}
    body = model.item_price_body(ITEM, {"price": "30,5", "contexts": [{"context": "indoor", "price": 28}]})
    assert body["price"] == {"value": 30.5} and body["priceByCatalog"] == [{"value": 28.0, "catalogContext": "INDOOR"}]
    only_ctx = model.item_price_body(ITEM, {"contexts": [{"context": "DEFAULT", "price": 12}]})
    assert "price" not in only_ctx and len(only_ctx["priceByCatalog"]) == 1
    assert "price" in fields_of(model.item_price_body, ITEM, {})
    assert "price" in fields_of(model.item_price_body, ITEM, {"price": 0})
    assert "itemId" in fields_of(model.item_price_body, "nao-uuid", {"price": 1})
    assert "contexts[0].price" in fields_of(model.item_price_body, ITEM, {"contexts": [{"context": "DEFAULT", "price": -2}]})

    assert model.item_status_body(ITEM, {"status": "unavailable"}) == {"itemId": ITEM, "statusByCatalog": [], "status": "UNAVAILABLE"}
    ctx_body = model.item_status_body(ITEM, {"contexts": [{"context": "whitelabel", "status": "UNAVAILABLE"}]})
    assert ctx_body == {"itemId": ITEM, "statusByCatalog": [{"status": "UNAVAILABLE", "catalogContext": "WHITELABEL"}]}
    assert "status" in fields_of(model.item_status_body, ITEM, {"status": "PAUSED"})
    assert "status" in fields_of(model.item_status_body, ITEM, {})
    assert "contexts[0].context" in fields_of(model.item_status_body, ITEM, {"contexts": [{"context": "X", "status": "AVAILABLE"}]})

    assert model.option_price_body(OPTION, {"price": 0})["price"] == {"value": 0.0}                      # adicional grátis
    assert model.option_status_body(OPTION, {"status": "AVAILABLE"}) == {"optionId": OPTION, "statusByCatalog": [], "status": "AVAILABLE"}
    assert "optionId" in fields_of(model.option_price_body, "x", {"price": 1})
    assert "price" in fields_of(model.option_price_body, OPTION, {"price": -1})


def test_batch_body_limits_and_shape():
    entries = [{"externalCode": f"SKU-{i}", "price": 10 + i} for i in range(500)]
    rows, params = model.batch_body({"entries": entries, "catalogContext": "default"}, kind="price")
    assert len(rows) == 500 and params == {"catalogContext": "DEFAULT"} and rows[0] == {"externalCode": "SKU-0", "price": {"value": 10.0}, "resources": ["ITEM"]}
    assert "entries" in fields_of(model.batch_body, {"entries": entries + [entries[0]]}, kind="price")
    assert "entries" in fields_of(model.batch_body, {"entries": []}, kind="price")
    assert "entries[0].productId" in fields_of(model.batch_body, {"entries": [{"price": 1}]}, kind="price")
    assert "entries[0].price" in fields_of(model.batch_body, {"entries": [{"externalCode": "A", "price": 0}]}, kind="price")
    assert "entries[0].productId" in fields_of(model.batch_body, {"entries": [{"productId": "x", "status": "AVAILABLE"}]}, kind="status")
    assert "catalogContext" in fields_of(model.batch_body, {"entries": [{"externalCode": "A", "price": 1}], "catalogContext": "X"}, kind="price")
    assert "entries[0].resources" in fields_of(model.batch_body, {"entries": [{"externalCode": "A", "price": 1, "resources": ["FOO"]}]}, kind="price")
    status_rows, params = model.batch_body({"entries": [{"productId": ITEM, "status": "unavailable", "resources": ["ITEM", "OPTION", "ITEM"]}]}, kind="status")
    assert status_rows == [{"productId": ITEM, "status": "UNAVAILABLE", "resources": ["ITEM", "OPTION"]}] and params == {}


def test_language_items_one_item_per_locale_with_own_text_and_price():
    data = {"categoryId": CATEGORY, "externalCode": "LANG-1", "languages": [
        {"locale": "pt-BR", "name": "Café com leite", "description": "Bebida quente", "price": 7.5},
        {"locale": "es-CO", "name": "Café con leche", "description": "Bebida caliente", "price": 8},
        {"locale": "en-US", "name": "Coffee with milk", "description": "Hot drink", "price": 9.25}]}
    built = model.language_items(data)
    assert [locale for _, _, locale in built] == ["pt-BR", "es-CO", "en-US"]
    assert [p["item"]["externalCode"] for p, _, _ in built] == ["LANG-1-PT-BR", "LANG-1-ES-CO", "LANG-1-EN-US"]
    assert [p["products"][0]["name"] for p, _, _ in built] == ["Café com leite", "Café con leche", "Coffee with milk"]
    assert [p["item"]["price"]["value"] for p, _, _ in built] == [7.5, 8.0, 9.25]
    assert len({ids["itemId"] for _, ids, _ in built}) == 3
    base = {"categoryId": CATEGORY, "languages": [{"locale": "pt-BR", "name": "A", "price": 1}]}
    assert "languages[0].locale" in fields_of(model.language_items, {**base, "languages": [{"locale": "fr-FR", "name": "A", "price": 1}]})
    assert "languages[1].locale" in fields_of(model.language_items, {**base, "languages": [base["languages"][0], base["languages"][0]]})
    assert "languages" in fields_of(model.language_items, {"categoryId": CATEGORY})
    assert "price" in fields_of(model.language_items, {**base, "languages": [{"locale": "pt-BR", "name": "A", "price": -1}]})
    assert "categoryId" in fields_of(model.language_items, {"languages": base["languages"]})


def test_interruption_rules():
    ok = {"description": "Pausa para manutenção", "start": "2026-12-02T12:00:00Z", "end": "2026-12-02T14:00:00Z"}
    body = model.interruption_body(ok, now=NOW)
    assert model.is_uuid4(body["id"]) and body["description"] == "Pausa para manutenção" and body["end"] == "2026-12-02T14:00:00Z"
    seven = {**ok, "end": "2026-12-09T12:00:00Z"}
    model.interruption_body(seven, now=NOW)                                                   # exatamente 7 dias é aceito
    assert "end" in fields_of(model.interruption_body, {**ok, "end": "2026-12-09T12:00:01Z"}, now=NOW)
    assert "end" in fields_of(model.interruption_body, {**ok, "end": "2026-12-02T11:00:00Z"}, now=NOW)       # fim antes do início
    assert "end" in fields_of(model.interruption_body, {**ok, "start": "2026-12-01T10:00:00Z", "end": "2026-12-01T11:00:00Z"}, now=NOW)
    assert "start" in fields_of(model.interruption_body, {**ok, "start": "ontem"}, now=NOW)
    assert "end" in fields_of(model.interruption_body, {**ok, "start": "2026-12-02T12:00:00"}, now=NOW)      # fusos misturados
    assert "description" in fields_of(model.interruption_body, {**ok, "description": ""}, now=NOW)
    assert "description" in fields_of(model.interruption_body, {**ok, "description": "d" * 201}, now=NOW)


def test_opening_hours_rules():
    ok = {"shifts": [{"dayOfWeek": "monday", "start": "09:00:00", "duration": 480}, {"dayOfWeek": "MONDAY", "start": "18:00:00", "duration": 300}]}
    body = model.opening_hours_body(TEST_MERCHANT, ok)
    assert body["storeId"] == TEST_MERCHANT and [s["dayOfWeek"] for s in body["shifts"]] == ["MONDAY", "MONDAY"]
    overlap = {"shifts": [ok["shifts"][0], {"dayOfWeek": "MONDAY", "start": "16:00:00", "duration": 120}]}
    assert "shifts[1].start" in fields_of(model.opening_hours_body, TEST_MERCHANT, overlap)
    assert "shifts[0].duration" in fields_of(model.opening_hours_body, TEST_MERCHANT, {"shifts": [{"dayOfWeek": "FRIDAY", "start": "22:00:00", "duration": 180}]})
    assert "shifts[0].dayOfWeek" in fields_of(model.opening_hours_body, TEST_MERCHANT, {"shifts": [{"dayOfWeek": "FUNDAY", "start": "09:00:00", "duration": 60}]})
    assert "shifts[0].start" in fields_of(model.opening_hours_body, TEST_MERCHANT, {"shifts": [{"dayOfWeek": "MONDAY", "start": "9:00", "duration": 60}]})
    assert "shifts[0].duration" in fields_of(model.opening_hours_body, TEST_MERCHANT, {"shifts": [{"dayOfWeek": "MONDAY", "start": "09:00:00", "duration": 0}]})
    assert "shifts" in fields_of(model.opening_hours_body, TEST_MERCHANT, {"shifts": []})


def test_diff_item_reports_only_real_differences():
    payload, _ = model.item_payload(item_data(**TWO_GROUPS, contexts=[{"context": "INDOOR", "price": 30}]))
    assert diff_item(payload, json.loads(json.dumps(payload))) == []
    other = json.loads(json.dumps(payload))
    other["item"]["price"] = {"value": 99}
    other["optionGroups"][0]["max"] = 2
    other["options"][0]["price"] = {"value": 1}
    other["item"]["contextModifiers"][0]["price"] = {"value": 1}
    found = diff_item(payload, other)
    assert "price" in found and "optionGroups.Ponto da carne.min/max" in found and "contextModifiers.INDOOR.price" in found
    assert any(f.startswith("options.") for f in found)
    assert diff_item(payload, {}) == ["item"]


# ====================================================================== fluxos com um mini-iFood
def test_category_create_update_and_audit_object():
    env = catalog_env()
    out = run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "Lanches Especiais", "index": 2}))
    sent = out["sent"]
    assert model.is_uuid4(sent["id"]) and sent["template"] == "DEFAULT" and sent["status"] == "AVAILABLE" and sent["index"] == 2
    assert env.cat.categories[sent["id"]]["name"] == "Lanches Especiais"
    (write,) = env.fake.writes()
    assert write.method == "POST" and write.path == f"{BASE_CAT}/catalogs/{CATALOG}/categories" and write.body == sent
    assert out["operation"]["outcome"] == "ok" and out["operation"]["auditPersisted"] is True and out["operation"]["upstreamStatus"] == 201

    ((path, raw),) = env.store.objects.items()
    assert path.startswith("ifood-audit/20231114/221320-") and path.endswith(".json")
    record = json.loads(raw)
    assert record["actor"] == "user:1" and record["merchantId"] == TEST_MERCHANT and record["stage"] == "preview" and record["method"] == "POST"
    assert record["endpoint"] == "/catalog/v2.0/merchants/{merchantId}/catalogs/{catalogId}/categories"          # sem ids reais
    assert record["request"]["name"] == "Lanches Especiais" and record["startedAt"] and record["finishedAt"] and record["deliberateInvalid"] is False

    out = run(env.svc.update_category(CTX, TEST_MERCHANT, CATALOG, sent["id"], {"name": "Lanches", "status": "unavailable"}))
    assert out["sent"] == {"name": "Lanches", "status": "UNAVAILABLE"}
    assert env.cat.categories[sent["id"]]["status"] == "UNAVAILABLE" and env.fake.writes()[-1].method == "PATCH"


def test_update_of_unknown_category_is_a_clear_not_found_with_operation_record():
    env = catalog_env()
    with pytest.raises(IFoodError) as exc:
        run(env.svc.update_category(CTX, TEST_MERCHANT, CATALOG, "99999999-aaaa-4bbb-8ccc-0000000000ff", {"name": "X"}))
    error = exc.value
    assert error.kind == "not_found" and error.http_status == 404 and error.upstream_status == 404 and error.upstream_code == "NotFound"
    operation = error.as_detail()["operation"]
    assert operation["outcome"] == "error" and operation["errorKind"] == "not_found" and operation["auditPersisted"] is True
    assert len(env.store.objects) == 1
    with pytest.raises(IFoodError) as exc:                                                                # id malformado: nem chega ao iFood
        run(env.svc.update_category(CTX, TEST_MERCHANT, CATALOG, "123", {"name": "X"}))
    assert exc.value.kind == "validation" and len(env.fake.calls) == 1


def test_simple_item_is_created_and_read_back():
    env = catalog_env()
    out = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(price="25,90")))
    assert out["verification"]["matched"] is True and out["verification"]["attempts"] == 1 and out["verification"]["withinBudget"] is True
    sent = out["sent"]
    assert sent["item"]["price"] == {"value": 25.9} and sent["optionGroups"] == [] and sent["options"] == [] and len(sent["products"]) == 1
    (write,) = env.fake.writes()
    assert write.method == "PUT" and write.path == f"{BASE_CAT}/items" and write.body == sent
    flat = run(env.svc.get_item(TEST_MERCHANT, out["ids"]["itemId"]))
    assert flat["item"]["id"] == out["ids"]["itemId"] and flat["products"][0]["name"] == "Hambúrguer Clássico"
    again = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(price=27, itemId=out["ids"]["itemId"], productId=out["ids"]["productId"],
                                                                  externalCode=out["ids"]["externalCode"])))
    assert again["ids"]["itemId"] == out["ids"]["itemId"] and env.cat.items[out["ids"]["itemId"]]["item"]["price"] == {"value": 27.0}


def test_item_with_two_option_groups_is_sent_and_confirmed():
    env = catalog_env()
    out = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(**TWO_GROUPS)))
    assert out["verification"]["matched"] is True
    sent = out["sent"]
    assert [(g["name"], g["min"], g["max"]) for g in sent["optionGroups"]] == [("Ponto da carne", 1, 1), ("Adicionais", 0, 3)]
    stored = env.cat.items[out["ids"]["itemId"]]
    assert stored["optionGroups"] == sent["optionGroups"] and len(stored["options"]) == 6
    assert diff_item(sent, stored) == []


def test_invalid_item_is_never_sent():
    env = catalog_env()
    with pytest.raises(IFoodError) as exc:
        run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(price=-5, name="x" * 200)))
    assert exc.value.kind == "validation" and {"price", "name"} <= set(exc.value.fields)
    assert env.fake.calls == [] and env.store.objects == {}


def test_price_change_is_confirmed_within_two_seconds_even_with_propagation_lag():
    env = catalog_env(lag=2)                                                  # 2 leituras ainda devolvem o preço antigo
    created = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data()))
    item_id = created["ids"]["itemId"]
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"price": "31,5"}))
    verification = out["verification"]
    assert out["sent"] == {"itemId": item_id, "priceByCatalog": [], "price": {"value": 31.5}}
    assert verification["matched"] is True and verification["attempts"] == 3 and verification["withinBudget"] is True
    assert 0 < verification["elapsedMs"] <= 2000
    assert env.clock.sleeps == [0.4, 0.4]
    assert env.cat.items[item_id]["item"]["price"] == {"value": 31.5}


def test_propagation_slower_than_two_seconds_is_reported_not_hidden():
    env = catalog_env(lag=50)
    created = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data()))
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, created["ids"]["itemId"], {"price": 40}))
    verification = out["verification"]
    assert verification["matched"] is False and verification["withinBudget"] is False and verification["verdict"] == "not_confirmed"
    # a janela de conferência continua sendo de 2 s; só há UMA leitura de diagnóstico depois dela (nunca conta para o limite)
    assert 1 <= len(env.clock.sleeps[:-1]) <= 5 and sum(env.clock.sleeps[:-1]) <= 2.0 + 1e-6 and verification["windowMs"] <= 2000
    assert verification["lateRead"] is True and verification["attemptsLog"][-1]["afterWindow"] is True and verification["limitMs"] == 2000


def test_verification_failure_to_read_is_reported_as_unknown():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/items/price", httpx.Response(200, json={}))
    fake.on("GET", f"{BASE_CAT}/items/{ITEM}/flat", httpx.Response(404, json={"code": "NotFound", "message": "x"}))
    env = build(fake)
    out = run(env.svc.set_item_price(CTX, TEST_MERCHANT, ITEM, {"price": 5}))
    assert out["verification"]["matched"] is None and out["verification"]["error"] == "not_found" and out["verification"]["withinBudget"] is False


def test_pause_and_reactivate_item():
    env = catalog_env()
    item_id = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data()))["ids"]["itemId"]
    paused = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "unavailable"}))
    assert paused["sent"] == {"itemId": item_id, "statusByCatalog": [], "status": "UNAVAILABLE"} and paused["verification"]["matched"] is True
    assert env.cat.items[item_id]["item"]["status"] == "UNAVAILABLE"
    back = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "AVAILABLE"}))
    assert back["verification"]["matched"] is True and env.cat.items[item_id]["item"]["status"] == "AVAILABLE"
    with pytest.raises(IFoodError) as exc:
        run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "PAUSED"}))
    assert exc.value.kind == "validation" and len(env.fake.writes()) == 3                                  # PUT + 2 PATCH, nada a mais


def test_price_and_status_per_sales_context():
    env = catalog_env()
    created = run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data(contexts=[
        {"context": "DEFAULT", "price": 25.9}, {"context": "WHITELABEL", "price": 27.9}, {"context": "INDOOR", "price": 29.9}])))
    assert created["verification"]["matched"] is True
    item_id = created["ids"]["itemId"]

    price = run(env.svc.set_item_price(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "indoor", "price": 31}]}))
    assert price["sent"] == {"itemId": item_id, "priceByCatalog": [{"value": 31.0, "catalogContext": "INDOOR"}]}      # sem preço geral
    assert price["verification"]["matched"] is True
    mods = {m["catalogContext"]: m for m in env.cat.items[item_id]["item"]["contextModifiers"]}
    assert mods["INDOOR"]["price"] == {"value": 31.0} and mods["DEFAULT"]["price"] == {"value": 25.9} and mods["WHITELABEL"]["price"] == {"value": 27.9}
    assert env.cat.items[item_id]["item"]["price"] == {"value": 25.9}                                       # preço geral intacto

    status = run(env.svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"contexts": [{"context": "WHITELABEL", "status": "UNAVAILABLE"}]}))
    assert status["verification"]["matched"] is True
    mods = {m["catalogContext"]: m for m in env.cat.items[item_id]["item"]["contextModifiers"]}
    assert mods["WHITELABEL"]["status"] == "UNAVAILABLE" and mods["DEFAULT"]["status"] == "AVAILABLE" and mods["INDOOR"]["status"] == "AVAILABLE"
    assert env.cat.items[item_id]["item"]["status"] == "AVAILABLE"                                           # status geral intacto


def test_languages_scenario_sends_three_items_with_own_prices_and_accents():
    env = catalog_env()
    data = {"categoryId": CATEGORY, "externalCode": "LANG-1", "languages": [
        {"locale": "pt-BR", "name": "Pão de açúcar", "description": "Doce típico", "price": 7.5},
        {"locale": "es-CO", "name": "Ñandú con piña", "description": "Descripción en español", "price": 8},
        {"locale": "en-US", "name": "Sugar bread", "description": "Typical sweet", "price": 9.25}]}
    out = run(env.svc.upsert_languages(CTX, TEST_MERCHANT, data))
    assert [r["locale"] for r in out["languages"]] == ["pt-BR", "es-CO", "en-US"]
    assert all(r["verification"]["matched"] is True for r in out["languages"])
    puts = [c for c in env.fake.writes() if c.method == "PUT"]
    assert [c.body["products"][0]["name"] for c in puts] == ["Pão de açúcar", "Ñandú con piña", "Sugar bread"]
    assert [c.body["item"]["price"]["value"] for c in puts] == [7.5, 8.0, 9.25]
    assert [c.body["item"]["externalCode"] for c in puts] == ["LANG-1-PT-BR", "LANG-1-ES-CO", "LANG-1-EN-US"]
    assert len(env.store.objects) == 3 and all("item.language." in json.loads(v)["action"] for v in env.store.objects.values())


def test_languages_validation_happens_before_the_first_language_is_sent():
    env = catalog_env()
    data = {"categoryId": CATEGORY, "languages": [{"locale": "pt-BR", "name": "OK", "price": 1}, {"locale": "es-CO", "name": "X" * 200, "price": 2}]}
    with pytest.raises(IFoodError) as exc:
        run(env.svc.upsert_languages(CTX, TEST_MERCHANT, data))
    assert exc.value.kind == "validation" and env.fake.calls == []


def test_option_price_and_status():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/options/price", httpx.Response(200, json={}))
    fake.on("PATCH", f"{BASE_CAT}/options/status", httpx.Response(200, json={}))
    env = build(fake)
    price = run(env.svc.set_option_price(CTX, TEST_MERCHANT, OPTION, {"price": 0, "contexts": [{"context": "INDOOR", "price": 1.5}]}))
    assert price["sent"] == {"optionId": OPTION, "priceByCatalog": [{"value": 1.5, "catalogContext": "INDOOR"}], "price": {"value": 0.0}}
    status = run(env.svc.set_option_status(CTX, TEST_MERCHANT, OPTION, {"status": "UNAVAILABLE"}))
    assert status["sent"] == {"optionId": OPTION, "statusByCatalog": [], "status": "UNAVAILABLE"}
    assert [c.path.rsplit("/", 1)[1] for c in fake.writes()] == ["price", "status"]
    with pytest.raises(IFoodError) as exc:
        run(env.svc.set_option_price(CTX, TEST_MERCHANT, "nao-uuid", {"price": 1}))
    assert exc.value.kind == "validation"


def test_batch_price_update_returns_batch_id_and_can_be_polled():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/products/price", httpx.Response(202, json={"batchId": "b-1", "url": "https://merchant-api.ifood.com.br/x"}))
    fake.on("GET", f"{BASE_CAT}/batch/b-1", httpx.Response(200, json={"batchId": "b-1", "status": "DONE", "summary": {"success": 150, "failure": 0}}))
    env = build(fake)
    entries = [{"externalCode": f"SKU-{i}", "price": 10 + i} for i in range(150)]
    out = run(env.svc.batch_update(CTX, TEST_MERCHANT, "price", {"entries": entries, "catalogContext": "DEFAULT"}))
    assert out["batchId"] == "b-1" and out["entries"] == 150
    (write,) = fake.writes()
    assert len(write.body) == 150 and write.query == {"catalogContext": "DEFAULT"} and write.body[0]["resources"] == ["ITEM"]
    assert run(env.svc.batch_status(TEST_MERCHANT, "b-1"))["summary"] == {"success": 150, "failure": 0}
    record = json.loads(next(iter(env.store.objects.values())))
    assert record["request"]["entries"] == 150 and len(record["request"]["sample"]) == 3                    # auditoria resume o lote


def test_batch_status_update_and_oversized_batch_never_sent():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/products/status", httpx.Response(202, json={"batchId": "b-2"}))
    env = build(fake)
    run(env.svc.batch_update(CTX, TEST_MERCHANT, "status", {"entries": [{"productId": ITEM, "status": "unavailable"}]}))
    assert fake.writes()[0].body == [{"productId": ITEM, "status": "UNAVAILABLE", "resources": ["ITEM"]}]
    with pytest.raises(IFoodError) as exc:
        run(env.svc.batch_update(CTX, TEST_MERCHANT, "price", {"entries": [{"externalCode": f"S{i}", "price": 1} for i in range(501)]}))
    assert exc.value.kind == "validation" and len(fake.writes()) == 1


# ====================================================================== cenários de erro do checklist
def test_scenario_item_not_found_is_handled():
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/items/status", httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"}))
    env = build(fake)
    out = run(env.svc.run_scenario(CTX, TEST_MERCHANT, "item_not_found", {}))
    assert out["handled"] == {"kind": "not_found", "httpStatus": 404, "upstreamCode": "NotFound", "message": "Item não encontrado"}
    assert out["expected"].startswith("404") and out["operation"]["outcome"] == "error"
    assert model.is_uuid4(fake.writes()[0].body["itemId"])


@pytest.mark.parametrize("name,expected_kind", [("missing_fields", "rejected"), ("invalid_price", "rejected"), ("invalid_json", "rejected")])
def test_scenarios_that_the_ifood_rejects_with_400(name, expected_kind):
    fake = FakeIFood()
    fake.on("PUT", f"{BASE_CAT}/items", httpx.Response(400, json={"code": "BadRequest", "message": "Requisição inválida"}))
    env = build(fake)
    out = run(env.svc.run_scenario(CTX, TEST_MERCHANT, name, {"categoryId": CATEGORY}))
    assert out["handled"]["kind"] == expected_kind and out["handled"]["httpStatus"] == 400 and out["handled"]["upstreamCode"] == "BadRequest"
    (write,) = fake.writes()
    if name == "invalid_price":
        assert write.body["item"]["price"] == {"value": -1}                                           # o preço inválido foi enviado de propósito
    if name == "invalid_json":
        assert write.body == "<json inválido>"                                                         # corpo JSON truncado de propósito
    if name == "missing_fields":
        assert write.body["products"] == []
    record = json.loads(next(iter(env.store.objects.values())))
    assert record["deliberateInvalid"] is True and record["action"] == f"scenario.{name}"
    if name == "invalid_json":
        assert record["request"] == "<corpo bruto inválido de propósito>"


def test_scenario_duplicate_external_code_conflict_and_requirements():
    fake = FakeIFood()
    fake.on("PUT", f"{BASE_CAT}/items", httpx.Response(409, json={"code": "Conflict", "message": "externalCode já existe"}))
    env = build(fake)
    out = run(env.svc.run_scenario(CTX, TEST_MERCHANT, "duplicate_external_code", {"categoryId": CATEGORY, "externalCode": "DUP-1"}))
    assert out["handled"]["kind"] == "conflict" and out["handled"]["httpStatus"] == 409
    assert fake.writes()[0].body["item"]["externalCode"] == "DUP-1"
    with pytest.raises(IFoodError) as exc:
        run(env.svc.run_scenario(CTX, TEST_MERCHANT, "duplicate_external_code", {"categoryId": CATEGORY}))
    assert exc.value.kind == "validation" and "externalCode" in exc.value.fields
    with pytest.raises(IFoodError) as exc:
        run(env.svc.run_scenario(CTX, TEST_MERCHANT, "invalid_price", {}))                                  # categoryId é obrigatório
    assert exc.value.kind == "validation" and "categoryId" in exc.value.fields


def test_scenario_reports_when_the_ifood_accepts_the_request():
    fake = FakeIFood()
    fake.on("PUT", f"{BASE_CAT}/items", httpx.Response(200, json={}))
    out = run(build(fake).svc.run_scenario(CTX, TEST_MERCHANT, "invalid_price", {"categoryId": CATEGORY}))
    assert out["handled"]["kind"] == "accepted" and out["handled"]["httpStatus"] == 200


def test_every_listed_scenario_exists_and_is_guarded():
    assert set(SCENARIOS) == {"item_not_found", "missing_fields", "invalid_price", "invalid_json", "duplicate_external_code"}
    env = build(stage="production")
    for name in SCENARIOS:
        with pytest.raises(IFoodError) as exc:
            run(env.svc.run_scenario(CTX, TEST_MERCHANT, name, {"categoryId": CATEGORY, "externalCode": "X"}))
        assert exc.value.kind == "not_allowed"
    assert env.seen == []


# ====================================================================== Merchant
def test_interruption_create_overlap_and_delete():
    fake = FakeIFood()
    now = datetime.now(timezone.utc)
    data = {"description": "Pausa para manutenção", "start": now.isoformat(timespec="seconds"),
            "end": (now + timedelta(hours=2)).isoformat(timespec="seconds")}
    fake.on("POST", f"{MERCHANT_BASE}/interruptions", lambda c: httpx.Response(201, json=c.body))
    fake.on("DELETE", f"{MERCHANT_BASE}/interruptions/int-1", httpx.Response(204))
    fake.on("GET", f"{MERCHANT_BASE}/interruptions", httpx.Response(200, json=[{"id": "int-1", "description": "x"}]))
    env = build(fake)
    out = run(env.svc.create_interruption(CTX, TEST_MERCHANT, data))
    assert model.is_uuid4(out["sent"]["id"]) and out["sent"]["description"] == "Pausa para manutenção"
    assert run(env.svc.interruptions(TEST_MERCHANT)) == [{"id": "int-1", "description": "x"}]
    deleted = run(env.svc.delete_interruption(CTX, TEST_MERCHANT, "int-1"))
    assert deleted["operation"]["outcome"] == "ok" and deleted["operation"]["upstreamStatus"] == 204
    assert [c.method for c in fake.writes()] == ["POST", "DELETE"]

    too_long = {**data, "end": (now + timedelta(days=8)).isoformat(timespec="seconds")}
    with pytest.raises(IFoodError) as exc:
        run(env.svc.create_interruption(CTX, TEST_MERCHANT, too_long))
    assert exc.value.kind == "validation" and "end" in exc.value.fields and len(fake.writes()) == 2

    fake.on("POST", f"{MERCHANT_BASE}/interruptions", httpx.Response(409, json={"code": "InterruptionOverlap", "message": "Pausa sobreposta"}))
    with pytest.raises(IFoodError) as exc:
        run(env.svc.create_interruption(CTX, TEST_MERCHANT, data))
    assert exc.value.kind == "conflict" and exc.value.http_status == 409 and exc.value.upstream_code == "InterruptionOverlap"


def test_opening_hours_put_replaces_all_and_reads_back():
    fake = FakeIFood()
    fake.on("PUT", f"{MERCHANT_BASE}/opening-hours", httpx.Response(201, json={}))
    fake.on("GET", f"{MERCHANT_BASE}/opening-hours", httpx.Response(200, json={"storeId": TEST_MERCHANT, "shifts": [{"dayOfWeek": "MONDAY", "start": "09:00:00", "duration": 480}]}))
    env = build(fake)
    shifts = [{"dayOfWeek": "monday", "start": "09:00:00", "duration": 480}, {"dayOfWeek": "TUESDAY", "start": "09:00:00", "duration": 480}]
    out = run(env.svc.put_opening_hours(CTX, TEST_MERCHANT, {"shifts": shifts}))
    assert out["sent"]["storeId"] == TEST_MERCHANT and [s["dayOfWeek"] for s in out["sent"]["shifts"]] == ["MONDAY", "TUESDAY"]
    assert fake.writes()[0].body == out["sent"]
    assert run(env.svc.opening_hours(TEST_MERCHANT))["shifts"][0]["dayOfWeek"] == "MONDAY"
    with pytest.raises(IFoodError):
        run(env.svc.put_opening_hours(CTX, TEST_MERCHANT, {"shifts": [shifts[0], {**shifts[0], "start": "10:00:00"}]}))
    assert len(fake.writes()) == 1


def test_merchant_reads_do_not_need_write_authorization():
    fake = FakeIFood()
    fake.on("GET", f"{MERCHANT_BASE}/interruptions", httpx.Response(200, json=[]))
    env = build(fake, stage="production", writes=False)                                                  # leitura vale até em produção
    assert run(env.svc.interruptions(TEST_MERCHANT)) == []
    assert fake.writes() == []


# ====================================================================== erros do iFood, retries e backoff
def option_price_env(rule):
    fake = FakeIFood()
    fake.on("PATCH", f"{BASE_CAT}/options/price", rule)
    return build(fake)


def option_price(env):
    return run(env.svc.set_option_price(CTX, TEST_MERCHANT, OPTION, {"price": 1}))


def test_server_errors_are_retried_with_exponential_backoff_then_succeed():
    attempts = []

    def flaky(call):
        attempts.append(1)
        return httpx.Response(500, json={"message": "falha"}) if len(attempts) < 3 else httpx.Response(200, json={})
    env = option_price_env(flaky)
    assert option_price(env)["operation"]["outcome"] == "ok"
    assert len(attempts) == 3 and env.sleeps == [0.5, 1.0]


def test_persistent_server_error_is_reported_after_three_attempts():
    env = option_price_env(httpx.Response(503, json={"message": "indisponível"}))
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    assert exc.value.kind == "upstream" and exc.value.http_status == 502 and len(env.fake.calls) == 3
    assert exc.value.as_detail()["operation"]["errorKind"] == "upstream"


@pytest.mark.parametrize("status,kind,http", [(400, "rejected", 422), (422, "rejected", 422), (404, "not_found", 404), (409, "conflict", 409),
                                              (403, "forbidden", 502)])
def test_client_errors_are_never_retried_and_keep_the_ifood_message(status, kind, http):
    env = option_price_env(httpx.Response(status, json={"code": "SomeCode", "message": "Mensagem clara do iFood"}))
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    error = exc.value
    assert error.kind == kind and error.http_status == http and error.upstream_status == status
    assert error.upstream_code == "SomeCode" and error.message == "Mensagem clara do iFood"
    assert len(env.fake.calls) == 1 and env.sleeps == []


def test_rate_limit_honors_retry_after_then_succeeds_or_reports():
    attempts = []

    def limited(call):
        attempts.append(1)
        return httpx.Response(429, headers={"Retry-After": "1"}, json={"message": "devagar"}) if len(attempts) == 1 else httpx.Response(200, json={})
    env = option_price_env(limited)
    option_price(env)
    assert len(attempts) == 2 and env.sleeps == [1.0]
    env = option_price_env(httpx.Response(429, headers={"Retry-After": "2"}, json={"message": "devagar"}))
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    assert exc.value.kind == "rate_limited" and exc.value.http_status == 429 and exc.value.retry_after == 2.0


def test_timeouts_are_retried_and_reported():
    def slow(call):
        raise httpx.ReadTimeout("lento")
    env = option_price_env(slow)
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    assert exc.value.kind == "timeout" and exc.value.http_status == 504 and len(env.fake.calls) == 3


def test_expired_token_is_renewed_once_and_the_write_repeated():
    attempts = []

    def rule(call):
        attempts.append(1)
        return httpx.Response(401, json={"message": "token expirado"}) if len(attempts) == 1 else httpx.Response(200, json={})
    env = option_price_env(rule)
    option_price(env)
    assert len(attempts) == 2
    env = option_price_env(httpx.Response(401, json={"message": "sempre"}))
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    assert exc.value.kind == "auth" and len(env.fake.calls) == 2


# ====================================================================== auditoria e segredos
def test_audit_failure_never_breaks_the_operation(capsys):
    env = catalog_env(store=MemoryStore(fail=True))
    out = run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "X"}))
    assert out["operation"]["outcome"] == "ok" and out["operation"]["auditPersisted"] is False
    assert any(r["event"] == "ifood_audit_persist_failed" for r in events(capsys, "ifood_audit_persist_failed"))


def test_audit_without_storage_still_emits_events(capsys):
    fake = FakeIFood()
    CatalogStore(fake)
    rt, _ = make_runtime(fake, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    audit = AuditTrail(None)
    svc = Homologation(rt.settings, rt.api, rt.reader, audit, stage=lambda: "preview", sleep=FakeClock().sleep, clock=FakeClock())
    out = run(svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "X"}))
    assert out["operation"]["auditPersisted"] is False and audit.storage_available() is False and run(audit.recent()) == []
    assert [r["phase"] for r in events(capsys)] == ["started", "finished"]


def test_audit_events_and_recent_listing_are_ordered():
    clock = [WALL]
    env = catalog_env(wall=lambda: clock[0])
    for name in ("Primeira", "Segunda", "Terceira"):
        run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": name}))
        clock[0] += 60
    records = run(env.audit.recent(2))
    assert [r["request"]["name"] for r in records] == ["Terceira", "Segunda"]
    assert env.audit.storage_available() is True
    assert len(run(env.audit.recent(50))) == 3


def test_audit_trims_huge_bodies():
    from backend.ifood_api.audit import MAX_BODY_CHARS, _trim
    huge = {"entries": ["x" * 100] * 1000}
    trimmed = _trim(huge)
    assert trimmed["truncated"] is True and len(trimmed["preview"]) == MAX_BODY_CHARS
    assert _trim({"a": 1}) == {"a": 1}


def test_no_credentials_in_errors_audit_records_or_logs(capsys):
    leaky = {"message": f"credencial {SECRET} token {TOKEN} id {CID}", "code": "Leaky"}
    env = catalog_env(store=MemoryStore())
    env.fake.on("PATCH", f"{BASE_CAT}/options/price", httpx.Response(400, json=leaky))
    with pytest.raises(IFoodError) as exc:
        option_price(env)
    run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "Segura"}))
    dumped = json.dumps(exc.value.as_detail(), ensure_ascii=False) + "".join(v.decode("utf-8") for v in env.store.objects.values()) + capsys.readouterr().out
    for secret in (SECRET, TOKEN, CID):
        assert secret not in dumped
    assert "[protegido]" in exc.value.message


def test_only_the_test_merchant_ever_reaches_the_ifood():
    env = catalog_env()
    run(env.svc.create_category(CTX, TEST_MERCHANT, CATALOG, {"name": "X"}))
    run(env.svc.upsert_item(CTX, TEST_MERCHANT, item_data()))
    assert env.fake.calls and all(TEST_MERCHANT in c.path and OTHER_MERCHANT not in c.path for c in env.fake.calls)
    paths = [p.split(" ", 1)[1] for p in env.seen]
    assert paths.count("/authentication/v1.0/oauth/token") == 1                                          # um único token, reaproveitado
    assert all(p.startswith(("/catalog/v2.0/merchants/", "/merchant/v1.0/merchants/")) for p in paths if "oauth" not in p)


# ====================================================================== rotas administrativas (app real, iFood falso)
BASE = "/api/ifood/official/homologation"
M = f"{BASE}/merchants/{TEST_MERCHANT}"
LANG_BODY = {"categoryId": CATEGORY, "languages": [{"locale": "pt-BR", "name": "Café", "price": 5}]}
WRITE_ROUTES = [
    ("POST", f"{M}/catalogs/{CATALOG}/categories", {"name": "X"}),
    ("PATCH", f"{M}/catalogs/{CATALOG}/categories/{CATEGORY}", {"name": "Y"}),
    ("PUT", f"{M}/items", item_data()),
    ("POST", f"{M}/items/languages", LANG_BODY),
    ("PATCH", f"{M}/items/{ITEM}/price", {"price": 10}),
    ("PATCH", f"{M}/items/{ITEM}/status", {"status": "UNAVAILABLE"}),
    ("PATCH", f"{M}/options/{OPTION}/price", {"price": 1}),
    ("PATCH", f"{M}/options/{OPTION}/status", {"status": "UNAVAILABLE"}),
    ("POST", f"{M}/availability/item/{ITEM}", {"action": "reactivate", "scope": "all"}),
    ("POST", f"{M}/availability/option/{OPTION}", {"action": "pause", "scope": "all", "itemId": ITEM}),
    ("POST", f"{M}/batch/price", {"entries": [{"externalCode": "SKU-1", "price": 5}]}),
    ("POST", f"{M}/error-scenarios/invalid_json", {"categoryId": CATEGORY}),
    ("POST", f"{M}/interruptions", {"description": "Pausa", "start": "2030-01-01T10:00:00Z", "end": "2030-01-01T12:00:00Z"}),
    ("DELETE", f"{M}/interruptions/int-1", None),
    ("PUT", f"{M}/opening-hours", {"shifts": [{"dayOfWeek": "MONDAY", "start": "09:00:00", "duration": 60}]}),
]
READ_ROUTES = [
    ("GET", f"{BASE}/status", None), ("GET", f"{BASE}/audit", None), ("GET", f"{M}/items/{ITEM}", None),
    ("GET", f"{M}/batch/b-1", None), ("GET", f"{M}/interruptions", None), ("GET", f"{M}/opening-hours", None),
]


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "segredo-de-teste-ficticio-com-mais-de-trinta-e-dois-caracteres")
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)


def http(role):
    client = TestClient(main_module.app)
    if role:
        client.cookies.set(main_module.SESSION_COOKIE, main_module._create_session(role))
    return client


def install(monkeypatch, *, stage="development", writes=True, test_merchant=TEST_MERCHANT, with_store=True):
    fake = FakeIFood()
    cat = CatalogStore(fake)
    rt, _ = make_runtime(fake, writes_enabled=writes, test_merchant_id=test_merchant)
    rt_mod.set_runtime(rt)
    if stage:
        monkeypatch.setenv("APP_ENV", stage)
    store = MemoryStore()
    if with_store:
        monkeypatch.setattr(main_module, "BLOB_TOKEN", "token-ficticio-do-blob")
        monkeypatch.setattr(main_module, "_object_store", lambda: store)
    return SimpleNamespace(fake=fake, cat=cat, store=store)


def call(client, method, path, body=None, *, confirm=TEST_MERCHANT):
    headers = {CONFIRM_HEADER: confirm} if confirm else {}
    return client.request(method, path, json=body, headers=headers)


@pytest.mark.parametrize("method,path,body", WRITE_ROUTES + READ_ROUTES)
def test_routes_require_an_administrator_before_touching_anything(portal, monkeypatch, method, path, body):
    def untouched():
        raise AssertionError("O iFood/runtime não deveria ser tocado antes da autorização.")
    monkeypatch.setattr(rt_mod, "get_runtime", untouched)
    assert call(http(None), method, path, body).status_code == 401
    assert call(http("franchise"), method, path, body).status_code == 403


@pytest.mark.parametrize("stage", ["", "production", "preview-ish"])
def test_routes_block_writes_outside_preview_or_development(portal, monkeypatch, stage):
    env = install(monkeypatch, stage=stage)
    for method, path, body in WRITE_ROUTES:
        response = call(http("admin"), method, path, body)
        assert response.status_code == 403 and response.json()["detail"]["code"] == "not_allowed", (method, path)
    assert env.fake.calls == [] and env.store.objects == {}


def test_routes_block_writes_without_flag_test_merchant_or_confirmation(portal, monkeypatch):
    env = install(monkeypatch, writes=False)
    assert call(http("admin"), "POST", f"{M}/catalogs/{CATALOG}/categories", {"name": "X"}).status_code == 403
    env = install(monkeypatch, test_merchant="")
    assert call(http("admin"), "POST", f"{M}/catalogs/{CATALOG}/categories", {"name": "X"}).status_code == 403
    env = install(monkeypatch)
    path = f"{M}/catalogs/{CATALOG}/categories"
    assert call(http("admin"), "POST", path, {"name": "X"}, confirm=None).status_code == 403
    assert call(http("admin"), "POST", path, {"name": "X"}, confirm=OTHER_MERCHANT).status_code == 403
    other = f"{BASE}/merchants/{OTHER_MERCHANT}/catalogs/{CATALOG}/categories"
    assert call(http("admin"), "POST", other, {"name": "X"}, confirm=OTHER_MERCHANT).status_code == 403
    assert env.fake.calls == []


def test_authorized_write_goes_through_with_audit_and_without_secrets(portal, monkeypatch):
    env = install(monkeypatch)
    response = call(http("admin"), "POST", f"{M}/catalogs/{CATALOG}/categories", {"name": "Lanches"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["sent"]["name"] == "Lanches" and data["operation"]["auditPersisted"] is True
    assert TOKEN not in response.text and SECRET not in response.text and CID not in response.text
    (write,) = env.fake.writes()
    assert write.path == f"{BASE_CAT}/catalogs/{CATALOG}/categories"
    ((_, raw),) = env.store.objects.items()
    assert json.loads(raw)["actor"] == "admin-legado" and json.loads(raw)["stage"] == "development"
    listed = call(http("admin"), "GET", f"{BASE}/audit").json()["records"]
    assert len(listed) == 1 and listed[0]["action"] == "category.create"


def test_full_item_flow_through_the_routes(portal, monkeypatch):
    env = install(monkeypatch)
    client = http("admin")
    created = call(client, "PUT", f"{M}/items", item_data(**TWO_GROUPS)).json()
    assert created["verification"]["matched"] is True
    item_id = created["ids"]["itemId"]
    price = call(client, "PATCH", f"{M}/items/{item_id}/price", {"price": 33}).json()
    assert price["verification"]["matched"] is True and price["sent"]["price"] == {"value": 33.0}
    paused = call(client, "PATCH", f"{M}/items/{item_id}/status", {"status": "UNAVAILABLE"}).json()
    assert paused["verification"]["matched"] is True
    flat = call(client, "GET", f"{M}/items/{item_id}").json()
    assert flat["item"]["status"] == "UNAVAILABLE" and flat["item"]["price"] == {"value": 33.0}
    assert len(env.store.objects) == 3


def test_route_validation_and_upstream_errors_are_visible(portal, monkeypatch):
    env = install(monkeypatch)
    client = http("admin")
    path = f"{M}/catalogs/{CATALOG}/categories"
    invalid = call(client, "POST", path, {"name": "x" * 101})
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "validation" and "name" in invalid.json()["detail"]["fields"]
    assert env.fake.calls == []
    broken = client.request("POST", path, content=b'{"name": ', headers={CONFIRM_HEADER: TEST_MERCHANT, "Content-Type": "application/json"})
    assert broken.status_code == 400 and broken.json()["detail"]["code"] == "validation"
    huge = client.request("POST", path, content=b" " * (600 * 1024) + b"{}", headers={CONFIRM_HEADER: TEST_MERCHANT, "Content-Type": "application/json"})
    assert huge.status_code == 413
    missing = call(client, "PATCH", f"{M}/catalogs/{CATALOG}/categories/99999999-aaaa-4bbb-8ccc-0000000000ff", {"name": "Z"})
    detail = missing.json()["detail"]
    assert missing.status_code == 404 and detail["code"] == "not_found" and detail["operation"]["outcome"] == "error"
    env.fake.on("POST", f"{MERCHANT_BASE}/interruptions", httpx.Response(409, json={"code": "InterruptionOverlap", "message": "Pausa sobreposta"}))
    now = datetime.now(timezone.utc)
    conflict = call(client, "POST", f"{M}/interruptions", {"description": "Pausa", "start": now.isoformat(timespec="seconds"),
                                                           "end": (now + timedelta(hours=1)).isoformat(timespec="seconds")})
    assert conflict.status_code == 409 and conflict.json()["detail"]["upstreamCode"] == "InterruptionOverlap"
    rejected = call(client, "POST", f"{M}/error-scenarios/missing_fields", {})
    assert rejected.status_code == 200 or rejected.status_code == 422


def test_scenario_route_returns_the_handled_error_with_http_200(portal, monkeypatch):
    env = install(monkeypatch)
    env.fake.on("PATCH", f"{BASE_CAT}/items/status", httpx.Response(404, json={"code": "NotFound", "message": "Item não encontrado"}))
    response = call(http("admin"), "POST", f"{M}/error-scenarios/item_not_found", {})
    assert response.status_code == 200 and response.json()["handled"]["kind"] == "not_found" and response.json()["handled"]["httpStatus"] == 404
    unknown = call(http("admin"), "POST", f"{M}/error-scenarios/drop_table", {})
    assert unknown.status_code == 422 and unknown.json()["detail"]["fields"]["scenario"]


def test_guard_state_route_and_official_status_route(portal, monkeypatch):
    install(monkeypatch)
    state = call(http("admin"), "GET", f"{BASE}/status?merchantId={TEST_MERCHANT}").json()
    assert state["canWrite"] is True and state["blockers"] == [] and state["stage"] == "development" and state["auditStorage"] is True
    assert state["testMerchantId"] == TEST_MERCHANT and state["confirmHeader"] == CONFIRM_HEADER
    other = call(http("admin"), "GET", f"{BASE}/status?merchantId={OTHER_MERCHANT}").json()
    assert other["canWrite"] is False and other["merchantIsTest"] is False
    official = call(http("admin"), "GET", "/api/ifood/official/status").json()
    assert official["writesEnabled"] is True and official["mode"] == "homologation"
    assert TOKEN not in json.dumps(official) and SECRET not in json.dumps(official)


def test_official_status_stays_read_only_when_writes_are_off(portal, monkeypatch):
    install(monkeypatch, writes=False)
    official = call(http("admin"), "GET", "/api/ifood/official/status").json()
    assert official["writesEnabled"] is False and official["mode"] == "read_only"
    state = call(http("admin"), "GET", f"{BASE}/status").json()
    assert state["canWrite"] is False and any("IFOOD_WRITES_ENABLED" in b for b in state["blockers"])
