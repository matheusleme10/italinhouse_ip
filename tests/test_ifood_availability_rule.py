"""Regressão — painel "Disponibilidade do catálogo" x `GET items/{itemId}/flat`.

Caso real reportado na homologação: o painel mostrava 8 itens em 4 categorias, todos "disponíveis", com zero pausas e zero
restrições, enquanto o `/flat` devolvia UNAVAILABLE na raiz e no DEFAULT para Parmegiana de Frango, Espaguete à Bolonhesa e
Hambúrguer Clássico (Sanduíche AVAILABLE). Depois de reativar SÓ a raiz da Parmegiana, o `/flat` passou a mostrar raiz AVAILABLE
com o modificador DEFAULT ainda UNAVAILABLE.

Causa raiz: `availability` era calculado SÓ a partir de `unsellableItems`; o item ausente dessa lista virava "disponível" e o status
efetivo do canal, o status da categoria e o desencontro de IDs eram ignorados. Aqui os formatos são os do iFood (modificador de status
só com `catalogContext`/`status`/`itemContextId`; `unsellableItems` com `categories[].restrictions`/`unsellableItems`/
`unsellablePizzaItems`). Nada toca a rede, o Blob ou o banco.
"""
import asyncio
import dataclasses
import json

import httpx
import pytest
from ifood_support import BASE_CAT, CATALOG, CATEGORY, TEST_MERCHANT, CatalogStore, FakeClock, FakeIFood, MemoryStore, make_runtime

from backend.ifood_api import availability as av
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.homologation import Homologation, WriteContext
from backend.ifood_api.service import merge_bundle_status, needs_status_confirmation, snapshot_rows

CATS = f"{BASE_CAT}/catalogs/{CATALOG}/categories"
UNS = f"{BASE_CAT}/catalogs/{CATALOG}/unsellableItems"
C_PRATOS, C_LANCHES, C_BEBIDAS, C_SOBREMESAS = "c-pratos", "c-lanches", "c-bebidas", "c-sobremesas"
CTX = WriteContext(actor="user:1", confirmation=TEST_MERCHANT)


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


# ------------------------------------------------------------------ formatos reais
def mod(context, status):
    """Modificador de status como o iFood o guarda: sem `price`, com `itemContextId`."""
    return {"catalogContext": context, "status": status, "itemContextId": f"ctx-{context.lower()}-0001"}


def item(iid, name, root, default=None, *, groups=None, **extra):
    """Item da listagem embutida. `default` = status do modificador DEFAULT (None = sem modificador, herda a raiz)."""
    return {"id": iid, "productId": f"p-{iid}", "name": name, "status": root, "price": {"value": 30.0}, "externalCode": iid.upper(),
            "contextModifiers": [mod("DEFAULT", default)] if default else [], **({"optionGroups": groups} if groups else {}), **extra}


def category(cid, name, items, status="AVAILABLE", **extra):
    return {"id": cid, "name": name, "status": status, "template": "DEFAULT", "items": items, **extra}


def reported_listing():
    """8 itens em 4 categorias, como no painel do relatório."""
    return [
        category(C_PRATOS, "Pratos", [item("parmegiana", "Parmegiana de Frango", "UNAVAILABLE", "UNAVAILABLE"),
                                      item("espaguete", "Espaguete à Bolonhesa", "UNAVAILABLE", "UNAVAILABLE")]),
        category(C_LANCHES, "Lanches", [item("hamburguer", "Hambúrguer Clássico", "UNAVAILABLE", "UNAVAILABLE"),
                                        item("sanduiche", "Sanduíche", "AVAILABLE", "AVAILABLE")]),
        category(C_BEBIDAS, "Bebidas", [item("refri", "Refrigerante", "AVAILABLE"), item("suco", "Suco", "AVAILABLE", "AVAILABLE")]),
        category(C_SOBREMESAS, "Sobremesas", [item("pudim", "Pudim", "AVAILABLE", "AVAILABLE"), item("brownie", "Brownie", "AVAILABLE")]),
    ]


def reader_with(listing, unsellable=None, *, unsellable_status=200, bundles=None, **overrides):
    """`unsellable=None` → `{"categories": []}` (o iFood não lista ninguém). `bundles` = {categoryId: bundle} de `/categories/{id}/items`."""
    fake = FakeIFood()
    fake.on("GET", f"{BASE_CAT}/catalogs", httpx.Response(200, json=[{"catalogId": CATALOG, "context": ["DEFAULT"], "status": "AVAILABLE",
                                                                      "groupId": "g-1", "modifiedAt": "2026-12-03T12:00:00Z"}]))
    fake.on("GET", CATS, lambda c: httpx.Response(200, json=json.loads(json.dumps(listing))))
    fake.on("GET", UNS, httpx.Response(unsellable_status, json=unsellable if unsellable is not None else {"categories": []}))
    for cid, bundle in (bundles or {}).items():
        fake.on("GET", f"{BASE_CAT}/categories/{cid}/items", httpx.Response(200, json=bundle))
    rt, _ = make_runtime(fake, **overrides)
    return rt, fake


def snapshot(listing, unsellable=None, **kw):
    rt, fake = reader_with(listing, unsellable, **kw)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    return snap, {i["id"]: i for i in snap["items"]}, fake


# ====================================================================== o caso reportado
def test_reported_items_unavailable_at_root_and_default_are_not_available_when_unsellable_is_empty():
    snap, by_id, fake = snapshot(reported_listing())
    for iid in ("parmegiana", "espaguete", "hamburguer"):
        i = by_id[iid]
        assert i["availability"] == av.UNEXPLAINED and i["available"] is False, iid
        assert i["status"] == "UNAVAILABLE" and i["rootStatus"] == "UNAVAILABLE" and i["statusSource"] == "modifier"
        assert i["evidence"] == "status" and i["reasonsSource"] == "status"
        assert [(r["code"], r["source"], r["kind"]) for r in i["reasons"]] == [("ITEM_STATUS_UNAVAILABLE", "status", av.UNEXPLAINED)]
    assert by_id["sanduiche"]["availability"] == av.AVAILABLE and by_id["sanduiche"]["available"] is True
    s = snap["summary"]
    assert s["items"] == 8 and s["categories"] == 4 and s["unavailableItems"] == 3
    assert s["byAvailability"] == {"available": 5, "manual_pause": 0, "temporary": 0, "restriction": 0, "unexplained": 3, "unknown": 0}
    assert sum(s["byAvailability"].values()) == s["items"]                    # os indicadores fecham com a listagem
    assert not any(c.path.endswith("/items") for c in fake.calls)             # contextModifiers vieram na listagem: nada de consulta extra


def test_root_reactivated_but_default_still_unavailable_stays_unavailable_and_flags_the_divergence():
    listing = reported_listing()
    listing[0]["items"][0] = item("parmegiana", "Parmegiana de Frango", "AVAILABLE", "UNAVAILABLE")     # só a raiz foi reativada
    snap, by_id, _ = snapshot(listing)
    p = by_id["parmegiana"]
    assert p["rootStatus"] == "AVAILABLE" and p["status"] == "UNAVAILABLE" and p["statusContext"] == "DEFAULT"
    assert p["availability"] == av.UNEXPLAINED and p["available"] is False
    assert p["rootDiffersFromContext"] is True and p["contexts"] == {"DEFAULT": "UNAVAILABLE"}
    assert p["contextDetail"]["DEFAULT"] == {"status": "UNAVAILABLE", "source": "modifier"}
    assert snap["summary"]["itemsWithRootContextDivergence"] == 1
    assert by_id["espaguete"]["rootDiffersFromContext"] is False


def test_item_missing_from_unsellable_items_is_never_available_by_omission():
    """Ausência em `unsellableItems` não é evidência de venda: o status efetivo e o da categoria decidem."""
    listing = [category("c1", "C", [item("a", "A", "UNAVAILABLE", "UNAVAILABLE"), item("b", "B", "AVAILABLE", "UNAVAILABLE"),
                                    item("c", "C", "UNAVAILABLE"), item("ok", "OK", "AVAILABLE", "AVAILABLE")]),
               category("c2", "Pausada", [item("d", "D", "AVAILABLE", "AVAILABLE")], status="UNAVAILABLE")]
    snap, by_id, _ = snapshot(listing, {"categories": []})
    assert {k: v["availability"] for k, v in by_id.items()} == {
        "a": av.UNEXPLAINED, "b": av.UNEXPLAINED, "c": av.UNEXPLAINED, "ok": av.AVAILABLE, "d": av.UNEXPLAINED}
    assert by_id["c"]["statusSource"] == "inherited"                          # sem modificador: herda a raiz UNAVAILABLE
    assert [r["code"] for r in by_id["d"]["reasons"]] == ["CATEGORY_STATUS_UNAVAILABLE"]
    assert by_id["d"]["categoryStatus"] == "UNAVAILABLE"


def test_item_without_any_status_is_unknown_not_available():
    listing = [category("c1", "C", [{"id": "x", "productId": "p-x", "name": "Sem status", "price": {"value": 5}, "contextModifiers": []},
                                    item("ok", "OK", "AVAILABLE", "AVAILABLE")])]
    snap, by_id, _ = snapshot(listing)
    assert by_id["x"]["availability"] == av.UNKNOWN and by_id["x"]["available"] is False and by_id["x"]["evidence"] == "no_data"
    assert snap["summary"]["unknownItems"] == 1 and snap["summary"]["unavailableItems"] == 1
    assert snap["reconciliation"]["itemsWithoutStatus"] == 1
    assert any("sem status" in w for w in snap["warnings"])
    assert {r["status"] for r in snapshot_rows(snap, "Loja")} == {"Ativo", "Indeterminado"}


# ====================================================================== contexto e herança
def test_context_status_inherits_the_root_and_only_the_catalog_context_decides():
    listing = [category("c1", "C", [
        item("inherit", "Herda a raiz", "UNAVAILABLE"),                                                          # sem modificador → raiz
        {**item("nostatus", "Modificador sem status", "AVAILABLE"), "contextModifiers": [{"catalogContext": "DEFAULT", "price": {"value": 9}}]},
        {**item("white", "Só WHITELABEL pausado", "AVAILABLE"), "contextModifiers": [mod("WHITELABEL", "UNAVAILABLE")]},
        item("other", "Raiz pausada, DEFAULT disponível", "UNAVAILABLE", "AVAILABLE"),
    ])]
    snap, by_id, _ = snapshot(listing)
    assert by_id["inherit"]["availability"] == av.UNEXPLAINED and by_id["inherit"]["statusSource"] == "inherited"
    assert by_id["nostatus"]["availability"] == av.AVAILABLE and by_id["nostatus"]["statusSource"] == "inherited"
    assert by_id["white"]["availability"] == av.AVAILABLE and by_id["white"]["partialContexts"] is True        # canal do catálogo vende
    assert by_id["other"]["availability"] == av.AVAILABLE and by_id["other"]["rootDiffersFromContext"] is True
    assert snap["catalog"]["statusContext"] == "DEFAULT"


def test_catalog_without_default_context_is_evaluated_in_its_own_context():
    fake = FakeIFood()
    fake.on("GET", f"{BASE_CAT}/catalogs", httpx.Response(200, json=[{"catalogId": CATALOG, "context": ["WHITELABEL"]}]))
    listing = [category("c1", "C", [{**item("a", "A", "AVAILABLE"), "contextModifiers": [mod("DEFAULT", "AVAILABLE"), mod("WHITELABEL", "UNAVAILABLE")]}])]
    fake.on("GET", CATS, httpx.Response(200, json=listing))
    fake.on("GET", UNS, httpx.Response(200, json={"categories": []}))
    rt, _ = make_runtime(fake)
    snap = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert snap["catalog"]["statusContext"] == "WHITELABEL"
    assert snap["items"][0]["availability"] == av.UNEXPLAINED and snap["items"][0]["statusContext"] == "WHITELABEL"


# ====================================================================== restrições do iFood x motivo desconhecido
def test_unavailable_with_unknown_reason_is_not_presumed_to_be_a_manual_pause():
    listing = [category("c1", "C", [item("paused", "Pausado pelo iFood", "UNAVAILABLE", "UNAVAILABLE"),
                                    item("silent", "Sem motivo", "UNAVAILABLE", "UNAVAILABLE")])]
    uns = {"categories": [{"id": "c1", "status": "AVAILABLE", "template": "DEFAULT", "restrictions": [],
                           "unsellableItems": [{"id": "paused", "productId": "p-paused", "restrictions": ["ITEM_PAUSED"]}]}]}
    _, by_id, _ = snapshot(listing, uns)
    assert by_id["paused"]["availability"] == av.MANUAL and by_id["paused"]["reasonsSource"] == "ifood"
    assert by_id["paused"]["evidence"] == "ifood_restriction"
    assert [r["code"] for r in by_id["paused"]["reasons"]] == ["ITEM_PAUSED"]                  # o código do iFood explica; sem duplicar
    assert by_id["silent"]["availability"] == av.UNEXPLAINED and by_id["silent"]["reasons"][0]["source"] == "status"
    assert av.MANUAL not in {i["availability"] for i in (by_id["silent"],)}


def test_category_restrictions_apply_to_every_item_even_when_no_item_is_listed():
    listing = [category("c1", "C", [item("a", "A", "AVAILABLE", "AVAILABLE"), item("b", "B", "AVAILABLE", "AVAILABLE")]),
               category("c2", "Viol", [item("c", "C", "AVAILABLE", "AVAILABLE")])]
    uns = {"categories": [{"id": "c1", "status": "UNAVAILABLE", "template": "DEFAULT", "restrictions": ["HAS_VIOLATION", "CATEGORY_PAUSED"],
                           "unsellableItems": []},
                          {"id": "c2", "restrictions": [], "unsellableItems": [{"id": "c", "productId": "p-c", "restrictions": ["ITEM_HAS_VIOLATION"]}]}]}
    _, by_id, _ = snapshot(listing, uns)
    for iid in ("a", "b"):
        assert by_id[iid]["availability"] == av.MANUAL
        assert {r["code"] for r in by_id[iid]["reasons"]} == {"HAS_VIOLATION", "CATEGORY_PAUSED"}
        assert all(r["known"] for r in by_id[iid]["reasons"])
    assert by_id["c"]["availability"] == av.RESTRICTION and by_id["c"]["reasons"][0]["code"] == "ITEM_HAS_VIOLATION"


def test_status_available_but_ifood_lists_a_restriction_is_still_unavailable():
    listing = [category("c1", "C", [item("a", "Sem preço", "AVAILABLE", "AVAILABLE")])]
    uns = {"categories": [{"id": "c1", "restrictions": [], "unsellableItems": [{"id": "a", "restrictions": ["ITEM_PRICE_MISSING"]}]}]}
    _, by_id, _ = snapshot(listing, uns)
    assert by_id["a"]["availability"] == av.RESTRICTION and by_id["a"]["available"] is False and by_id["a"]["status"] == "AVAILABLE"


def test_unsellable_endpoint_failure_keeps_the_status_based_classification():
    snap, by_id, _ = snapshot(reported_listing(), unsellable_status=404)
    assert by_id["parmegiana"]["availability"] == av.UNEXPLAINED and by_id["sanduiche"]["availability"] == av.AVAILABLE
    assert snap["reconciliation"]["unsellableRead"] is False and any("unsellableItems" in w for w in snap["warnings"])


# ====================================================================== IDs entre categorias, itens, produtos e adicionais
def test_unsellable_ids_are_matched_by_item_then_by_product_and_mismatches_are_reported():
    listing = [category("c1", "C", [item("a", "A", "AVAILABLE", "AVAILABLE"), item("b", "B", "AVAILABLE", "AVAILABLE"),
                                    item("pz", "Massa", "AVAILABLE", "AVAILABLE")])]
    uns = {"categories": [{"id": "c1", "restrictions": [], "unsellableItems": [
        {"id": "a", "productId": "p-a", "restrictions": ["ITEM_PAUSED"]},
        {"id": "outro-id", "productId": "p-b", "restrictions": ["ITEM_OUT_OF_STOCK"]},          # id diferente: casa pelo produto
        {"id": "fantasma", "productId": "p-nao-existe", "restrictions": ["ITEM_PAUSED"]}],
        "unsellablePizzaItems": {"crusts": [{"id": "pz", "restrictions": ["ITEM_PAUSED"]}], "toppings": [], "edges": [], "sizes": []}},
        {"id": "c-fantasma", "restrictions": ["CATEGORY_PAUSED"], "unsellableItems": []}]}
    snap, by_id, _ = snapshot(listing, uns)
    assert by_id["a"]["availability"] == av.MANUAL and by_id["a"]["matchedBy"] == "id"
    assert by_id["b"]["availability"] == av.TEMPORARY and by_id["b"]["matchedBy"] == "product"
    assert by_id["pz"]["availability"] == av.MANUAL                                               # peça de pizza casa por id
    rec = snap["reconciliation"]
    assert rec["unmatchedEntries"] == ["fantasma"] and rec["unmatchedCategories"] == ["c-fantasma"] and rec["matchedByProduct"] == 1
    assert any("não correspondem a nenhum item" in w for w in snap["warnings"])
    assert any("nenhuma categoria listada" in w for w in snap["warnings"])


# ====================================================================== adicionais
def option(oid, root, default=None, **extra):
    return {"id": oid, "productId": f"po-{oid}", "name": f"Adicional {oid}", "status": root, "price": {"value": 2.0},
            "contextModifiers": [mod("DEFAULT", default)] if default else [], **extra}


def test_addons_use_the_same_effective_status_rule_and_the_group_status():
    groups = [{"id": "g1", "name": "Molhos", "status": "AVAILABLE", "min": 0, "max": 2, "options": [
                   option("on", "AVAILABLE", "AVAILABLE"), option("root-off", "UNAVAILABLE", "UNAVAILABLE"),
                   option("ctx-off", "AVAILABLE", "UNAVAILABLE"), option("inherit-off", "UNAVAILABLE"),
                   {"id": "nostatus", "productId": "po-nostatus", "price": {"value": 1}, "contextModifiers": []}]},
              {"id": "g2", "name": "Grupo pausado", "status": "UNAVAILABLE", "min": 0, "max": 1, "options": [option("blocked", "AVAILABLE", "AVAILABLE")]}]
    snap, by_id, _ = snapshot([category("c1", "C", [item("a", "A", "AVAILABLE", "AVAILABLE", groups=groups)])])
    g1, g2 = by_id["a"]["optionGroups"]
    opts = {o["id"]: o for o in g1["options"]}
    assert opts["on"]["available"] is True and opts["on"]["availability"] == av.AVAILABLE
    for oid in ("root-off", "ctx-off", "inherit-off"):
        assert opts[oid]["available"] is False and opts[oid]["availability"] == av.UNEXPLAINED and opts[oid]["blockedBy"] == "option", oid
    assert opts["ctx-off"]["rootStatus"] == "AVAILABLE" and opts["ctx-off"]["status"] == "UNAVAILABLE" and opts["ctx-off"]["statusSource"] == "modifier"
    assert opts["inherit-off"]["statusSource"] == "inherited"
    assert opts["nostatus"]["available"] is None and opts["nostatus"]["availability"] == av.UNKNOWN   # sem status: nunca "disponível"
    assert (g1["unavailableOptions"], g1["pausedOptions"], g1["unknownOptions"], g1["available"]) == (3, 3, 1, True)
    blocked = g2["options"][0]
    assert g2["available"] is False and blocked["available"] is False and blocked["blockedBy"] == "group"
    s = snap["summary"]
    assert (s["unavailableOptions"], s["pausedOptions"], s["unknownOptions"]) == (4, 4, 1)
    assert by_id["a"]["availability"] == av.AVAILABLE                                                  # complemento não torna o item indisponível


# ====================================================================== uma só regra para indicadores, filtros e listagem
def test_indicators_filters_and_listing_share_one_availability_rule():
    uns = {"categories": [{"id": C_BEBIDAS, "restrictions": ["CATEGORY_PAUSED"], "unsellableItems": []}]}
    snap, by_id, _ = snapshot(reported_listing(), uns)
    items = snap["items"]
    not_available = [i for i in items if i["availability"] != av.AVAILABLE]
    assert all(i["available"] == (i["availability"] == av.AVAILABLE) for i in items)                  # o booleano nunca diverge do tipo
    assert snap["summary"]["unavailableItems"] == len(not_available)
    assert snap["summary"]["byAvailability"] == {k: sum(1 for i in items if i["availability"] == k) for k in av.KINDS}
    rows = snapshot_rows(snap, "Loja")
    assert [r["rowsName"] for r in rows if r["status"] == "Ativo"] == [i["name"] for i in items if i["available"]]
    assert {i["id"] for i in not_available} == {"parmegiana", "espaguete", "hamburguer", "refri", "suco"}   # Bebidas pausada pela categoria
    assert by_id["refri"]["availability"] == av.MANUAL and by_id["pudim"]["availability"] == av.AVAILABLE


# ====================================================================== formato da listagem embutida x listagem por categoria
def bundle_for(items):
    return {"categoryId": "c", "items": items, "products": [], "optionGroups": [], "options": []}


def test_embedded_listing_without_context_modifiers_is_confirmed_by_the_category_listing():
    """Se a listagem embutida não mostra o status por canal, o modificador DEFAULT vem de `GET /categories/{id}/items`."""
    listing = [category(C_PRATOS, "Pratos", [{k: v for k, v in item("parmegiana", "Parmegiana de Frango", "AVAILABLE").items() if k != "contextModifiers"},
                                             {k: v for k, v in item("sanduiche", "Sanduíche", "AVAILABLE").items() if k != "contextModifiers"}]),
               category(C_LANCHES, "Vazia", [])]
    assert needs_status_confirmation(listing)
    bundles = {C_PRATOS: bundle_for([item("parmegiana", "Parmegiana", "AVAILABLE", "UNAVAILABLE"), item("sanduiche", "Sanduíche", "AVAILABLE", "AVAILABLE")])}
    snap, by_id, fake = snapshot(listing, bundles=bundles)
    assert by_id["parmegiana"]["availability"] == av.UNEXPLAINED and by_id["parmegiana"]["statusFrom"] == "category_items"
    assert by_id["parmegiana"]["rootDiffersFromContext"] is True and by_id["sanduiche"]["availability"] == av.AVAILABLE
    assert [c.path for c in fake.calls if c.path.endswith("/items")] == [f"{BASE_CAT}/categories/{C_PRATOS}/items"]   # só categoria com itens
    assert snap["reconciliation"]["categoriesConfirmed"] == 1 and snap["reconciliation"]["statusConfirmedPerCategory"] == 2


def test_missing_status_is_completed_from_the_category_listing_without_overwriting_the_embedded_value():
    category_node = category("c", "C", [{"id": "a", "productId": "p", "contextModifiers": []},
                                        {"id": "b", "productId": "p2", "status": "AVAILABLE", "contextModifiers": []}])
    bundle = bundle_for([item("a", "A", "UNAVAILABLE", "UNAVAILABLE"), item("b", "B", "UNAVAILABLE", "UNAVAILABLE")])
    assert merge_bundle_status(category_node, bundle) == 1
    a, b = category_node["items"]
    assert a["status"] == "UNAVAILABLE" and a["contextModifiers"] == [] and a["statusFrom"] == "category_items"
    assert b["status"] == "AVAILABLE" and "statusFrom" not in b                                       # o que veio embutido não é sobrescrito


def test_confirmation_that_cannot_answer_is_reported_instead_of_trusting_the_root_silently():
    listing = [category(C_PRATOS, "Pratos", [{k: v for k, v in item("a", "A", "AVAILABLE").items() if k != "contextModifiers"}])]
    snap, by_id, _ = snapshot(listing)                                                               # sem rota de bundle → 404
    assert by_id["a"]["availability"] == av.AVAILABLE and snap["reconciliation"]["categoriesConfirmed"] == 0
    assert any("confirmação por categoria não respondeu" in w for w in snap["warnings"])


def test_embedded_listing_that_already_has_the_context_data_makes_no_extra_calls():
    snap, _, fake = snapshot(reported_listing())
    assert not needs_status_confirmation(reported_listing())
    assert not any(c.path.endswith("/items") for c in fake.calls) and snap["reconciliation"]["categoriesConfirmed"] == 0


# ====================================================================== atualização dos dados depois de escrever
def write_env(ttl=30.0):
    """iFood simulado com estado: a listagem embutida reflete o que o PATCH gravou (formato real, só o contexto DEFAULT)."""
    fake = FakeIFood()
    store = CatalogStore(fake, catalog_contexts=("DEFAULT",))
    hits = {"categories": 0}

    def listing(_call):
        hits["categories"] += 1
        rows = [{**{k: v for k, v in e["item"].items() if k != "categoryId"}, "name": "Parmegiana de Frango"} for e in store.items.values()]
        return httpx.Response(200, json=[category(CATEGORY, "Pratos", rows)])

    fake.on("GET", CATS, listing)
    fake.on("GET", UNS, httpx.Response(200, json={"categories": []}))
    rt, _ = make_runtime(fake, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    rt.reader.settings = dataclasses.replace(rt.reader.settings, snapshot_ttl=ttl)               # cache real de 30 s (o helper usa 0)
    clock = FakeClock()
    svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: MemoryStore(), wall_clock=lambda: 1_700_000_000.0),
                       stage=lambda: "preview", sleep=clock.sleep, clock=clock)
    return rt, svc, store, hits


def test_a_write_invalidates_the_cached_snapshot_so_the_next_read_shows_the_new_state():
    rt, svc, store, hits = write_env()
    created = run(svc.upsert_item(CTX, TEST_MERCHANT, {"categoryId": CATEGORY, "name": "Parmegiana de Frango", "price": 39.9}))
    item_id = created["ids"]["itemId"]
    first = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert first["cached"] is False and {i["id"]: i["availability"] for i in first["items"]} == {item_id: av.AVAILABLE}
    assert run(rt.reader.catalog_snapshot(TEST_MERCHANT))["cached"] is True and hits["categories"] == 1      # cache ativo antes da escrita

    run(svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE", "contexts": [{"context": "DEFAULT", "status": "UNAVAILABLE"}]}))
    after = run(rt.reader.catalog_snapshot(TEST_MERCHANT))                                         # SEM refresh=True
    assert after["cached"] is False and hits["categories"] == 2
    assert {i["id"]: i["availability"] for i in after["items"]} == {item_id: av.UNEXPLAINED}

    run(svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "AVAILABLE"}))                  # só a raiz: o DEFAULT segue UNAVAILABLE
    root_only = run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    i = root_only["items"][0]
    assert i["rootStatus"] == "AVAILABLE" and i["status"] == "UNAVAILABLE" and i["availability"] == av.UNEXPLAINED
    assert i["rootDiffersFromContext"] is True


def test_a_failed_write_also_drops_the_cache_because_it_may_have_been_applied():
    rt, svc, store, hits = write_env()
    item_id = run(svc.upsert_item(CTX, TEST_MERCHANT, {"categoryId": CATEGORY, "name": "X", "price": 10}))["ids"]["itemId"]
    run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert rt.reader.invalidate("nao-e-uuid") == 1                                                  # id inválido não quebra: limpa tudo
    run(rt.reader.catalog_snapshot(TEST_MERCHANT))
    assert run(rt.reader.catalog_snapshot(TEST_MERCHANT))["cached"] is True
    store.items.pop(item_id)                                                                       # o PATCH vai falhar (item inexistente)
    with pytest.raises(IFoodError):
        run(svc.set_item_status(CTX, TEST_MERCHANT, item_id, {"status": "UNAVAILABLE"}))
    assert run(rt.reader.catalog_snapshot(TEST_MERCHANT))["cached"] is False


def test_a_snapshot_started_before_a_write_is_not_cached():
    fake = FakeIFood()
    rt, _ = make_runtime(fake)
    rt.reader.settings = dataclasses.replace(rt.reader.settings, snapshot_ttl=30.0)
    fake.on("GET", f"{BASE_CAT}/catalogs", httpx.Response(200, json=[{"catalogId": CATALOG, "context": ["DEFAULT"]}]))
    fake.on("GET", CATS, httpx.Response(200, json=[category("c", "C", [item("a", "A", "AVAILABLE", "AVAILABLE")])]))

    def unsellable(_call):
        rt.reader.invalidate(TEST_MERCHANT)                                                        # uma escrita termina no meio da leitura
        return httpx.Response(200, json={"categories": []})

    fake.on("GET", UNS, unsellable)
    assert run(rt.reader.catalog_snapshot(TEST_MERCHANT))["cached"] is False
    assert run(rt.reader.catalog_snapshot(TEST_MERCHANT))["cached"] is False                       # a leitura "velha" não ficou em cache
    assert rt.reader._cache == {}


def test_snapshot_carries_the_read_time_so_a_stale_view_is_visible():
    snap, _, _ = snapshot(reported_listing())
    assert snap["fetchedAt"].endswith("+00:00") and snap["cached"] is False
