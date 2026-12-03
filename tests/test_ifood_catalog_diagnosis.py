"""Etapa 1 — "3 categorias e 0 itens": causa (parâmetro deprecated `include_items`), verificação por categoria e
diferença entre catálogo vazio e falha de leitura. Offline, dados fictícios."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from ifood_support import BASE_CAT, CATALOG, CATEGORY, SECRET, TEST_MERCHANT, TOKEN, FakeIFood, make_runtime

import backend.main as main_module
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.service import bundle_to_items, shape_of

C2 = "99999999-aaaa-4bbb-8ccc-000000000002"
ITEM = "aaaaaaaa-0000-4000-8000-000000000001"
PRODUCT = "bbbbbbbb-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("Teste tentou usar a rede real.")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    rt_mod.set_runtime(None)
    yield
    rt_mod.set_runtime(None)


def run(coro):
    return asyncio.run(coro)


CATS_PATH = f"{BASE_CAT}/catalogs/{CATALOG}/categories"


def categories(with_items: bool):
    items = [{"id": ITEM, "productId": PRODUCT, "name": "Item de teste", "status": "AVAILABLE", "price": {"value": 20},
              "contextModifiers": []}] if with_items else []
    base = [{"id": CATEGORY, "name": "Lanches", "status": "AVAILABLE", "index": 0, "template": "DEFAULT"},
            {"id": C2, "name": "Bebidas", "status": "AVAILABLE", "index": 1, "template": "DEFAULT"}]
    if with_items:
        base[0]["items"] = items
    return base


def bundle(n_items=1):
    return {"categoryId": CATEGORY,
            "items": [{"id": ITEM, "type": "DEFAULT", "categoryId": CATEGORY, "status": "AVAILABLE", "price": {"value": 20},
                       "externalCode": "X1", "productId": PRODUCT}][:n_items],
            "products": [{"id": PRODUCT, "name": "Hambúrguer", "description": "Pão e carne",
                          "optionGroups": [{"id": "g1", "min": 1, "max": 2, "index": 0}]},
                         {"id": "p-opt", "name": "Bacon"}],
            "optionGroups": [{"id": "g1", "name": "Extras", "status": "AVAILABLE", "externalCode": "G1", "index": 0, "min": 0, "max": 1,
                              "optionGroupType": "SPECIFICATION", "optionIds": ["o1"]}],
            "options": [{"id": "o1", "status": "AVAILABLE", "index": 0, "productId": "p-opt", "price": {"value": 3}, "externalCode": "O1"}]}


def base_fake() -> FakeIFood:
    fake = FakeIFood()
    fake.on("GET", f"{BASE_CAT}/catalogs", httpx.Response(200, json=[{"catalogId": CATALOG, "context": ["DEFAULT"], "status": "AVAILABLE"}]))
    fake.on("GET", f"{CATS_PATH.rsplit('/categories', 1)[0]}/unsellableItems", httpx.Response(200, json={"categories": []}))
    return fake


# ------------------------------------------------------------------ causa raiz
def test_categories_are_requested_with_includeItems_and_items_come_back():
    """O iFood só embute os itens com `includeItems`; `include_items` (deprecated) devolve as categorias SEM itens."""
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories("includeItems" in c.query)))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    call = next(c for c in fake.calls if c.path == CATS_PATH)
    assert call.query == {"includeItems": "true"} and "include_items" not in call.query
    assert snap["summary"]["categories"] == 2 and snap["summary"]["items"] == 1
    assert snap["diagnosis"] == {"verdict": "has_items", "itemsSource": "embedded", "readOk": True, "message": "Itens lidos do iFood."}
    assert not any(c.path.endswith("/items") for c in fake.calls)       # nenhuma consulta extra quando os itens vieram embutidos


def test_snapshot_lists_every_category_even_the_empty_ones():
    """A tela de homologação precisa das categorias vazias (é nelas que se cria o primeiro item)."""
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories("includeItems" in c.query)))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert [(c["id"], c["name"], c["items"]) for c in snap["categories"]] == [(CATEGORY, "Lanches", 1), (C2, "Bebidas", 0)]
    assert snap["categories"][0]["status"] == "AVAILABLE" and snap["categories"][1]["index"] == 1


def test_deprecated_param_alone_reproduces_the_symptom():
    """Reprodução do relato: com o parâmetro antigo, 3 categorias e 0 itens (aqui 2 categorias)."""
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories("includeItems" in c.query)))
    rt, _ = make_runtime(fake)
    payload = run(rt.api.get(CATS_PATH, label="x", params={"include_items": "true"}))
    assert len(payload) == 2 and not any(cat.get("items") for cat in payload)


# ------------------------------------------------------------------ verificação por categoria
def test_items_are_read_per_category_when_not_embedded():
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories(False)))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", lambda c: httpx.Response(200, json=bundle()))
    fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", lambda c: httpx.Response(200, json={"categoryId": C2, "items": [], "products": [],
                                                                                          "optionGroups": [], "options": []}))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert snap["summary"]["items"] == 1 and snap["diagnosis"]["itemsSource"] == "per_category" and snap["diagnosis"]["verdict"] == "has_items"
    item = snap["items"][0]
    assert item["name"] == "Hambúrguer" and item["description"] == "Pão e carne" and item["externalCode"] == "X1"
    group = item["optionGroups"][0]
    assert (group["name"], group["min"], group["max"]) == ("Extras", 1, 2)          # min/max vêm da relação do produto
    assert group["options"][0]["name"] == "Bacon" and group["options"][0]["price"] == 3.0


def test_empty_catalog_is_reported_as_empty_not_as_a_read_failure():
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories(False)))
    for cid in (CATEGORY, C2):
        fake.on("GET", f"{BASE_CAT}/categories/{cid}/items", httpx.Response(200, json={"categoryId": cid, "items": []}))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert snap["summary"] == {**snap["summary"], "categories": 2, "items": 0}
    assert snap["diagnosis"]["verdict"] == "empty_catalog" and snap["diagnosis"]["readOk"] is True
    assert "não é falha de leitura" in snap["diagnosis"]["message"].lower()
    assert [c.path for c in fake.calls if c.path.endswith("/items")] == [f"{BASE_CAT}/categories/{CATEGORY}/items", f"{BASE_CAT}/categories/{C2}/items"]


def test_failure_while_confirming_items_is_a_read_error_not_an_empty_catalog():
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories(False)))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(500, json={"message": "falha interna"}))
    fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", httpx.Response(500, json={"message": "falha interna"}))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert snap["diagnosis"]["verdict"] == "read_error" and snap["diagnosis"]["readOk"] is False
    assert any("itens da categoria indisponíveis" in w for w in snap["warnings"])


def test_auth_errors_while_confirming_items_still_propagate():
    from backend.ifood_api.errors import IFoodError
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories(False)))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(401, json={"message": "token"}))
    rt, _ = make_runtime(fake)
    with pytest.raises(IFoodError) as error:
        run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert error.value.kind == "auth"


def test_bundle_to_items_handles_missing_pieces():
    assert bundle_to_items(None) == [] and bundle_to_items({"items": "x"}) == [] and bundle_to_items([]) == []
    items = bundle_to_items({"items": [{"id": "i", "productId": "ghost"}], "products": [], "optionGroups": [], "options": []})
    assert items[0]["id"] == "i" and items[0]["optionGroups"] == []


# ------------------------------------------------------------------ diagnóstico
def diag(fake, **kwargs):
    rt, _ = make_runtime(fake)
    return run(rt.reader.catalog_diagnostics(TEST_MERCHANT, **kwargs))


def test_diagnostics_ok_compares_current_and_deprecated_parameters():
    fake = base_fake()
    fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories("includeItems" in c.query)))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(200, json=bundle()))
    fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", httpx.Response(200, json={"items": []}))
    fake.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[{"id": PRODUCT, "name": "Hambúrguer"}]))
    out = diag(fake)
    assert out["verdict"] == "ok"
    by_name = {s["name"]: s for s in out["steps"]}
    assert by_name["categories?includeItems=true"]["items"] == 1
    assert by_name["categories?include_items=true (deprecated)"]["items"] == 0         # a prova da causa


def test_diagnostics_verdicts():
    def fake_with(cat_items, per_category, products, legacy_items=None):
        fake = base_fake()
        fake.on("GET", CATS_PATH, lambda c: httpx.Response(200, json=categories(
            legacy_items if "include_items" in c.query else cat_items)))
        fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(200, json=bundle() if per_category else {"items": []}))
        fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", httpx.Response(200, json={"items": []}))
        fake.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[{"id": PRODUCT, "name": "P"}] if products else []))
        return fake
    assert diag(fake_with(True, False, False))["verdict"] == "ok"
    assert diag(fake_with(False, True, False))["verdict"] == "items_not_embedded"
    assert diag(fake_with(False, False, True))["verdict"] == "products_without_items"
    assert diag(fake_with(False, False, False))["verdict"] == "empty_catalog"
    assert diag(fake_with(False, False, False, legacy_items=True))["verdict"] == "legacy_param_only"


def test_diagnostics_read_error_and_no_categories():
    fake = base_fake()
    fake.on("GET", CATS_PATH, httpx.Response(400, json={"message": "parâmetro inválido"}))
    fake.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[]))
    out = diag(fake)
    assert out["verdict"] == "read_error" and any(s.get("ok") is False for s in out["steps"])
    fake2 = base_fake()
    fake2.on("GET", CATS_PATH, httpx.Response(200, json=[]))
    fake2.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[]))
    assert diag(fake2)["verdict"] == "no_categories"


def test_diagnostics_reports_structure_never_values():
    secret_name, secret_desc = "Receita Secreta da Casa", "Segredo industrial"
    cats = categories(True)
    cats[0]["items"][0]["name"] = secret_name
    cats[0]["items"][0]["description"] = secret_desc
    fake = base_fake()
    fake.on("GET", CATS_PATH, httpx.Response(200, json=cats))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(200, json=bundle()))
    fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", httpx.Response(200, json={"items": []}))
    fake.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[{"id": PRODUCT, "name": secret_name}]))
    blob = json.dumps(diag(fake), ensure_ascii=False)
    assert secret_name not in blob and secret_desc not in blob and ITEM not in blob and PRODUCT not in blob
    assert blob.count(TEST_MERCHANT) == 1                                  # só o eco do merchantId pedido (nenhum ID vindo do iFood)
    assert '"productId"' in blob and '"items"' in blob                    # mas os NOMES dos campos aparecem


def test_shape_of_masks_values_and_limits_depth():
    shaped = shape_of({"a": {"b": {"c": {"d": 1}}}, "list": [{"x": "valor-secreto"}], "n": None, "s": "texto"})
    text = json.dumps(shaped)
    assert "valor-secreto" not in text and "texto" not in text
    assert shaped["list"] == {"type": "list", "length": 1, "sample": {"x": "str"}} and shaped["n"] == "null"


# ------------------------------------------------------------------ rotas
@pytest.fixture
def session_env(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "segredo-de-teste-ficticio-com-mais-de-trinta-e-dois-caracteres")
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")


def http(role):
    client = TestClient(main_module.app)
    if role:
        client.cookies.set(main_module.SESSION_COOKIE, main_module._create_session(role))
    return client


def test_diagnostics_route_requires_admin_and_hides_secrets(session_env, monkeypatch):
    path = f"/api/ifood/official/merchants/{TEST_MERCHANT}/catalog/diagnostics"
    original = rt_mod.get_runtime
    monkeypatch.setattr(rt_mod, "get_runtime", lambda: (_ for _ in ()).throw(AssertionError("iFood não deveria ser tocado")))
    assert http(None).get(path).status_code == 401 and http("franchise").get(path).status_code == 403
    monkeypatch.setattr(rt_mod, "get_runtime", original)
    fake = base_fake()
    fake.on("GET", CATS_PATH, httpx.Response(200, json=categories(False)))
    fake.on("GET", f"{BASE_CAT}/categories/{CATEGORY}/items", httpx.Response(200, json={"items": []}))
    fake.on("GET", f"{BASE_CAT}/categories/{C2}/items", httpx.Response(200, json={"items": []}))
    fake.on("GET", f"{BASE_CAT}/products", httpx.Response(200, json=[]))
    rt, _ = make_runtime(fake)
    rt_mod.set_runtime(rt)
    response = http("admin").get(path)
    assert response.status_code == 200 and response.json()["verdict"] == "empty_catalog"
    assert response.headers["cache-control"] == "no-store"
    assert TOKEN not in response.text and SECRET not in response.text
