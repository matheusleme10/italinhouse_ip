"""Pausar e reativar pela listagem (um clique): o portal monta o PATCH a partir do estado REAL do item, relê o iFood e só afirma
sucesso quando o item está de fato no estado pedido.

Causa raiz do "reativei, mas não voltou para Disponíveis" (reproduzida nos testes abaixo):
  * a reativação só pela RAIZ (`status: AVAILABLE`) não toca o `contextModifier` do canal DEFAULT, que continua UNAVAILABLE;
    o status efetivo do canal (o que vale para o cliente) segue UNAVAILABLE. O HTTP 200 do PATCH e a conferência da raiz
    pareciam "sucesso";
  * a categoria pausada (CATEGORY_PAUSED) ou uma restrição de `unsellableItems` continuam bloqueando o item mesmo com o
    status do item correto — e nada disso era dito ao usuário.
Tudo offline: iFood simulado com estado (formato real: só o contexto DEFAULT, modificador sem `price`).
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from ifood_support import BASE_CAT, CATALOG, CATEGORY, OTHER_MERCHANT, TEST_MERCHANT, CatalogStore, FakeClock, FakeIFood, MemoryStore, make_runtime

import backend.main as main_module
from backend.ifood_api import availability_ops as ops
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.homologation import CONFIRM_HEADER, Homologation, WriteContext

CATS = f"{BASE_CAT}/catalogs/{CATALOG}/categories"
UNS = f"{BASE_CAT}/catalogs/{CATALOG}/unsellableItems"
ITEM = "aaaaaaaa-0000-4000-8000-000000000001"
OPTION = "cccccccc-0000-4000-8000-000000000001"
GROUP = "dddddddd-0000-4000-8000-000000000001"
CTX = WriteContext(actor="user:1", confirmation=TEST_MERCHANT)
AVAILABLE, UNAVAILABLE = "AVAILABLE", "UNAVAILABLE"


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


def mod(context, status):
    """Modificador de status como o iFood o guarda: sem `price`, com `itemContextId`."""
    return {"catalogContext": context, "status": status, "itemContextId": f"ctx-{context.lower()}-0001"}


def seed(store, *, root, default=None, extra=(), item_id=ITEM, name="Parmegiana de Frango", option=None):
    """Item no iFood simulado. `default` = status do modificador DEFAULT (None = sem modificador, herda a raiz).
    `option` = (raiz, status DEFAULT|None) cria um grupo com um adicional."""
    mods = ([mod("DEFAULT", default)] if default else []) + [mod(c, s) for c, s in extra]
    stored = {"item": {"id": item_id, "productId": f"p-{item_id[:8]}", "status": root, "price": {"value": 39.9}, "externalCode": "PARM",
                       "categoryId": CATEGORY, "contextModifiers": mods},
              "products": [{"id": f"p-{item_id[:8]}", "name": name}], "optionGroups": [], "options": []}
    if option:
        opt_root, opt_default = option
        stored["optionGroups"] = [{"id": GROUP, "name": "Adicionais", "status": AVAILABLE, "min": 0, "max": 2, "options": [{"id": OPTION}]}]
        stored["options"] = [{"id": OPTION, "productId": "p-bacon", "status": opt_root, "price": {"value": 4.5},
                              "contextModifiers": [mod("DEFAULT", opt_default)] if opt_default else []}]
    store.items[item_id] = stored
    return stored


def build_env(*, contexts=("DEFAULT",), lag=0, writes=True, stage="preview", ttl=30.0, category_status=AVAILABLE, unsellable=None):
    """iFood simulado com estado: listagem por categoria e `unsellableItems` refletem o que o PATCH gravou."""
    fake = FakeIFood()
    store = CatalogStore(fake, lag=lag, catalog_contexts=contexts)
    state = SimpleNamespace(category_status=category_status, unsellable=unsellable, listings=0)

    def listing(_call):
        state.listings += 1
        rows = []
        for stored in store.items.values():
            row = {k: v for k, v in stored["item"].items() if k != "categoryId"}
            row["name"] = stored["products"][0]["name"]
            if stored["optionGroups"]:
                options = {o["id"]: o for o in stored["options"]}
                row["optionGroups"] = [{**g, "options": [options[o["id"]] for o in g["options"]]} for g in stored["optionGroups"]]
            rows.append(row)
        return httpx.Response(200, json=[{"id": CATEGORY, "name": "Pratos", "status": state.category_status, "template": "DEFAULT", "items": rows}])

    fake.on("GET", CATS, listing)
    fake.on("GET", UNS, lambda _c: httpx.Response(200, json=state.unsellable or {"categories": []}))
    rt, _ = make_runtime(fake, writes_enabled=writes, test_merchant_id=TEST_MERCHANT)
    rt.reader.settings = dataclasses.replace(rt.reader.settings, snapshot_ttl=ttl)
    clock = FakeClock()
    media = MemoryStore()
    svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: media, wall_clock=lambda: 1_700_000_000.0),
                       stage=lambda: stage, sleep=clock.sleep, clock=clock)
    return SimpleNamespace(svc=svc, fake=fake, store=store, rt=rt, state=state, media=media, clock=clock)


def change(env, action, *, scope="all", kind="item", entity=None, **extra):
    entity = entity or (ITEM if kind == "item" else OPTION)
    data = {"action": action, "scope": scope, "catalogId": CATALOG, **extra}
    if kind == "option":
        data.setdefault("itemId", ITEM)
    return run(env.svc.change_availability(CTX, TEST_MERCHANT, kind, entity, data))


def status_writes(env):
    return [c for c in env.fake.writes() if c.path.endswith("/items/status") or c.path.endswith("/options/status")]


def snap_item(env, item_id=ITEM):
    """Leitura que a tela faria logo depois (sem refresh): deve vir do cache já atualizado pela operação."""
    snap = run(env.rt.reader.catalog_snapshot(TEST_MERCHANT, catalog_id=CATALOG))          # a tela sempre pede o catálogo já conhecido
    return snap, next(i for i in snap["items"] if i["id"] == item_id)


# ====================================================================== a causa raiz
def test_root_only_reactivation_leaves_the_channel_modifier_unavailable__the_reported_cause():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)                                # item pausado só no canal DEFAULT
    run(env.svc.set_item_status(CTX, TEST_MERCHANT, ITEM, {"status": AVAILABLE}))        # o caminho antigo: só a raiz
    _snap, item = snap_item(env)
    assert item["rootStatus"] == AVAILABLE and item["status"] == UNAVAILABLE             # raiz "ok", canal pausado
    assert item["availability"] != "available" and item["rootDiffersFromContext"] is True


def test_reactivate_sends_the_channel_modifier_and_the_item_returns_to_available():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    [sent] = status_writes(env)
    assert sent.body == {"itemId": ITEM, "statusByCatalog": [{"status": AVAILABLE, "catalogContext": "DEFAULT"}]}   # a raiz já estava certa
    assert result["outcome"] == "confirmed" and result["ok"] is True and result["wrote"] is True
    assert result["after"]["availability"] == "available" and result["after"]["status"] == AVAILABLE
    assert result["remaining"] == []
    snap, item = snap_item(env)                                                        # a listagem seguinte já mostra o item como disponível
    assert snap["cached"] is True and item["availability"] == "available"
    assert snap["summary"]["byAvailability"]["available"] == 1 and snap["summary"]["unavailableItems"] == 0


def test_reactivate_item_paused_at_root_and_channel_reactivates_both():
    env = build_env()
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)                              # o caso do relatório (pausado em tudo)
    result = change(env, "reactivate")
    [sent] = status_writes(env)
    assert sent.body["status"] == AVAILABLE and sent.body["statusByCatalog"] == [{"status": AVAILABLE, "catalogContext": "DEFAULT"}]
    assert result["outcome"] == "confirmed" and snap_item(env)[1]["availability"] == "available"


def test_reactivate_item_paused_only_at_the_root_sends_only_the_root():
    env = build_env()
    seed(env.store, root=UNAVAILABLE)                                                   # sem modificador: o canal herda a raiz
    result = change(env, "reactivate")
    [sent] = status_writes(env)
    assert sent.body == {"itemId": ITEM, "statusByCatalog": [], "status": AVAILABLE}
    assert result["outcome"] == "confirmed" and snap_item(env)[1]["availability"] == "available"


def test_pause_sets_root_and_channel_and_the_listing_stops_showing_it_as_available():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=AVAILABLE)
    result = change(env, "pause")
    [sent] = status_writes(env)
    assert sent.body["status"] == UNAVAILABLE and sent.body["statusByCatalog"] == [{"status": UNAVAILABLE, "catalogContext": "DEFAULT"}]
    assert result["outcome"] == "confirmed" and result["ok"] is True
    assert result["after"]["availability"] != "available"
    assert snap_item(env)[0]["summary"]["byAvailability"]["available"] == 0


def test_nothing_is_written_when_the_item_is_already_in_the_requested_state():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=AVAILABLE)
    result = change(env, "reactivate")
    assert env.fake.writes() == [] and result["wrote"] is False
    assert result["outcome"] == "unchanged" and result["ok"] is True and "já estava" in result["message"]
    assert not any(k.startswith("ifood-audit/") for k in env.media.objects)             # nada foi escrito, nada a auditar


# ====================================================================== não declarar sucesso sem estar disponível
def test_item_stays_unavailable_when_its_category_is_paused_and_the_reason_is_reported():
    env = build_env(category_status=UNAVAILABLE,
                    unsellable={"categories": [{"id": CATEGORY, "restrictions": ["CATEGORY_PAUSED"], "unsellableItems": []}]})
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    assert result["wrote"] is True and result["technical"]["verification"]["confirmed"] is True        # o status do item mudou de verdade…
    assert result["outcome"] == "blocked" and result["ok"] is False                       # …mas o item NÃO está disponível
    assert [r["code"] for r in result["remaining"]] == ["CATEGORY_PAUSED"]
    assert "categoria" in result["message"].lower() and "continua indisponível" in result["message"]
    assert snap_item(env)[1]["availability"] != "available"


def test_a_restriction_listed_by_ifood_after_the_change_is_reported_not_hidden():
    uns = {"categories": [{"id": CATEGORY, "restrictions": [], "unsellableItems": [{"id": ITEM, "productId": f"p-{ITEM[:8]}", "restrictions": ["ITEM_PAUSED"]}]}]}
    env = build_env(unsellable=uns)                                                      # o iFood ainda lista ITEM_PAUSED (atraso/contradição)
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    assert result["outcome"] == "blocked" and result["ok"] is False
    assert [r["code"] for r in result["remaining"]] == ["ITEM_PAUSED"] and "ITEM_PAUSED" in result["message"]


def test_http_200_alone_is_never_a_success__not_confirmed_when_the_read_still_shows_the_old_value():
    env = build_env(lag=50)                                                               # o iFood aceita, mas a leitura segue antiga
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    assert result["technical"]["verification"]["accepted"]["ok"] is True and result["technical"]["verification"]["confirmed"] is False
    assert result["outcome"] == "not_confirmed" and result["ok"] is False
    assert result["propagation"]["withinLimit"] is False and result["propagation"]["confirmed"] is False
    assert result["technical"]["verification"]["limitMs"] == 2000                                      # o limite de homologação não foi ampliado


def test_propagation_time_is_measured_and_reported_within_the_two_second_limit():
    env = build_env(lag=2)
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    assert result["outcome"] == "confirmed"
    assert result["propagation"] == {"confirmed": True, "withinLimit": True, "propagationMs": result["technical"]["verification"]["propagationMs"],
                                     "limitMs": 2000, "verdict": "confirmed_within_limit"}
    assert 0 < result["propagation"]["propagationMs"] <= 2000


def test_confirmation_after_the_limit_is_confirmed_but_flagged_as_over_the_limit():
    env = build_env(lag=6)
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    assert result["technical"]["verification"]["verdict"] == "confirmed_over_limit"
    assert result["outcome"] == "confirmed" and result["propagation"]["withinLimit"] is False
    assert "fora do limite" in result["message"]


def test_when_the_listing_cannot_be_reread_the_outcome_is_unverified_not_success():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    env.fake.on("GET", CATS, httpx.Response(500, json={"message": "falha"}))              # a releitura da listagem falha
    result = change(env, "reactivate")
    assert result["technical"]["verification"]["confirmed"] is True                                    # o item mudou no iFood…
    assert result["outcome"] == "unverified" and result["ok"] is False and result["after"] is None
    assert "não foi possível reler" in result["message"].lower()


# ====================================================================== canais
def test_scoped_pause_touches_only_the_selected_channel():
    env = build_env(contexts=("DEFAULT", "WHITELABEL"))
    seed(env.store, root=AVAILABLE)
    result = change(env, "pause", scope="WHITELABEL")
    [sent] = status_writes(env)
    assert sent.body == {"itemId": ITEM, "statusByCatalog": [{"status": UNAVAILABLE, "catalogContext": "WHITELABEL"}]}   # sem raiz
    assert result["outcome"] == "confirmed" and result["scope"] == "WHITELABEL"
    assert result["after"]["contexts"] == {"DEFAULT": AVAILABLE, "WHITELABEL": UNAVAILABLE}
    assert snap_item(env)[1]["availability"] == "available"                              # o canal principal (DEFAULT) segue vendendo


def test_scope_all_in_a_multi_channel_catalog_reactivates_every_channel():
    env = build_env(contexts=("DEFAULT", "WHITELABEL"))
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE, extra=[("WHITELABEL", UNAVAILABLE)])
    result = change(env, "reactivate")
    [sent] = status_writes(env)
    assert sent.body["status"] == AVAILABLE
    assert {e["catalogContext"] for e in sent.body["statusByCatalog"]} == {"DEFAULT", "WHITELABEL"}
    assert result["outcome"] == "confirmed" and set(result["after"]["contexts"].values()) == {AVAILABLE}


def test_a_channel_the_catalog_does_not_have_is_refused_before_any_write():
    env = build_env()                                                                     # catálogo só com DEFAULT
    seed(env.store, root=UNAVAILABLE)
    with pytest.raises(IFoodError) as exc:
        change(env, "reactivate", scope="INDOOR")
    assert exc.value.kind == "validation" and "scope" in (exc.value.fields or {})
    assert env.fake.writes() == []


def test_single_channel_catalog_treats_its_only_channel_as_everything():
    env = build_env()
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)
    change(env, "reactivate", scope="DEFAULT")
    [sent] = status_writes(env)
    assert sent.body["status"] == AVAILABLE                                               # a raiz acompanha: nada fica pausado "por baixo"


# ====================================================================== adicionais
def test_addon_reactivation_sends_the_channel_modifier_and_confirms_the_addon():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=AVAILABLE, option=(AVAILABLE, UNAVAILABLE))
    result = change(env, "reactivate", kind="option")
    [sent] = status_writes(env)
    assert sent.path.endswith("/options/status")
    assert sent.body == {"optionId": OPTION, "statusByCatalog": [{"status": AVAILABLE, "catalogContext": "DEFAULT"}]}
    assert result["outcome"] == "confirmed" and result["after"]["available"] is True
    snap, item = snap_item(env)
    assert item["optionGroups"][0]["options"][0]["available"] is True


def test_addon_paused_in_the_group_is_reported_as_blocked_by_the_group():
    env = build_env()
    stored = seed(env.store, root=AVAILABLE, default=AVAILABLE, option=(AVAILABLE, UNAVAILABLE))
    stored["optionGroups"][0]["status"] = UNAVAILABLE                                     # o grupo inteiro está pausado
    result = change(env, "reactivate", kind="option")
    assert result["outcome"] == "blocked" and result["ok"] is False
    assert "grupo" in result["message"].lower() and result["remaining"][0]["scope"] == "option_group"


def test_addon_without_the_owner_item_is_refused_before_any_write():
    env = build_env()
    seed(env.store, root=AVAILABLE, option=(AVAILABLE, UNAVAILABLE))
    with pytest.raises(IFoodError) as exc:
        run(env.svc.change_availability(CTX, TEST_MERCHANT, "option", OPTION, {"action": "reactivate", "scope": "all"}))
    assert exc.value.kind == "validation" and "itemId" in (exc.value.fields or {})
    assert env.fake.writes() == []


# ====================================================================== travas, validação e auditoria
@pytest.mark.parametrize("kwargs,ctx,merchant", [
    ({"stage": "production"}, CTX, TEST_MERCHANT),
    ({"stage": ""}, CTX, TEST_MERCHANT),
    ({"writes": False}, CTX, TEST_MERCHANT),
    ({}, WriteContext(actor="user:1", confirmation=None), TEST_MERCHANT),
    ({}, WriteContext(actor="user:1", confirmation=OTHER_MERCHANT), TEST_MERCHANT),
    ({}, WriteContext(actor="user:1", confirmation=OTHER_MERCHANT), OTHER_MERCHANT),
])
def test_all_write_locks_apply_and_nothing_reaches_ifood_when_blocked(kwargs, ctx, merchant):
    env = build_env(**kwargs)
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    with pytest.raises(IFoodError) as exc:
        run(env.svc.change_availability(ctx, merchant, "item", ITEM, {"action": "reactivate", "scope": "all", "catalogId": CATALOG}))
    assert exc.value.kind == "not_allowed"
    assert env.fake.calls == []                                                           # nem leitura, nem escrita


@pytest.mark.parametrize("kind,entity,data,field", [
    ("item", ITEM, {"action": "apagar", "scope": "all"}, "action"),
    ("item", ITEM, {"action": "pause", "scope": "TUDO"}, "scope"),
    ("item", "nao-e-uuid", {"action": "pause", "scope": "all"}, "id"),
    ("combo", ITEM, {"action": "pause", "scope": "all"}, "kind"),
    ("item", ITEM, {"scope": "all"}, "action"),
])
def test_invalid_requests_are_refused_without_touching_ifood(kind, entity, data, field):
    env = build_env()
    seed(env.store, root=AVAILABLE)
    with pytest.raises(IFoodError) as exc:
        run(env.svc.change_availability(CTX, TEST_MERCHANT, kind, entity, data))
    assert exc.value.kind == "validation" and field in (exc.value.fields or {})
    assert env.fake.calls == []


def test_the_write_is_audited_with_the_verification_and_without_secrets():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    records = [json.loads(v) for k, v in env.media.objects.items() if k.startswith("ifood-audit/")]
    assert records and records[-1]["action"] == "item.availability" and records[-1]["outcome"] == "ok"
    assert records[-1]["verification"]["verdict"] == "confirmed_within_limit"
    assert result["technical"]["operation"]["opId"] == records[-1]["opId"]
    blob = json.dumps(records) + json.dumps(result)
    assert "client-secret-ficticio" not in blob and "token-ficticio" not in blob


def test_detail_for_administrators_keeps_payload_attempts_and_ids_out_of_the_main_message():
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    result = change(env, "reactivate")
    for noisy in (ITEM, "statusByCatalog", "PATCH", "HTTP"):
        assert noisy not in result["message"]                                             # a mensagem é para o operador, sem UUID/payload
    technical = result["technical"]
    assert technical["sent"]["itemId"] == ITEM and technical["verification"]["attemptsLog"] and technical["operation"]["opId"]


# ====================================================================== o planejamento (funções puras)
@pytest.mark.parametrize("entity,action,scope,contexts,root,by_context", [
    ({"status": AVAILABLE, "contextModifiers": [mod("DEFAULT", UNAVAILABLE)]}, "reactivate", "all", ["DEFAULT"], None, ["DEFAULT"]),
    ({"status": UNAVAILABLE, "contextModifiers": [mod("DEFAULT", UNAVAILABLE)]}, "reactivate", "all", ["DEFAULT"], AVAILABLE, ["DEFAULT"]),
    ({"status": UNAVAILABLE, "contextModifiers": []}, "reactivate", "all", ["DEFAULT"], AVAILABLE, []),
    ({"status": AVAILABLE, "contextModifiers": [mod("DEFAULT", AVAILABLE)]}, "pause", "all", ["DEFAULT"], UNAVAILABLE, ["DEFAULT"]),
    ({"status": AVAILABLE, "contextModifiers": []}, "pause", "WHITELABEL", ["DEFAULT", "WHITELABEL"], None, ["WHITELABEL"]),
    ({"status": UNAVAILABLE, "contextModifiers": []}, "reactivate", "INDOOR", ["DEFAULT", "INDOOR"], None, ["INDOOR"]),
    ({"status": AVAILABLE, "contextModifiers": [mod("DEFAULT", AVAILABLE)]}, "reactivate", "all", ["DEFAULT"], None, []),
])
def test_plan_builds_the_minimum_patch_that_changes_the_effective_status(entity, action, scope, contexts, root, by_context):
    plan = ops.plan(entity, action=action, scope=scope, contexts=contexts)
    assert plan["root"] == root and [e["context"] for e in plan["byContext"]] == by_context
    assert plan["noop"] is (root is None and not by_context)


def test_plan_ignores_stale_modifiers_of_channels_the_catalog_does_not_have():
    entity = {"status": AVAILABLE, "contextModifiers": [mod("DEFAULT", AVAILABLE), mod("INDOOR", UNAVAILABLE)]}
    assert ops.plan(entity, action="reactivate", scope="all", contexts=["DEFAULT"])["noop"] is True


def test_plan_without_known_catalog_contexts_falls_back_to_the_existing_modifiers():
    entity = {"status": AVAILABLE, "contextModifiers": [mod("DEFAULT", UNAVAILABLE)]}
    plan = ops.plan(entity, action="reactivate", scope="all", contexts=None)
    assert [e["context"] for e in plan["byContext"]] == ["DEFAULT"]


# ====================================================================== HTTP (rota administrativa)
BASE = "/api/ifood/official/homologation"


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


def install(monkeypatch, env, *, stage="development"):
    rt_mod.set_runtime(env.rt)
    if stage:
        monkeypatch.setenv("APP_ENV", stage)
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "token-ficticio-do-blob")
    monkeypatch.setattr(main_module, "_object_store", lambda: env.media)


def post(client, body, *, merchant=TEST_MERCHANT, confirm=TEST_MERCHANT, kind="item", entity=ITEM):
    headers = {CONFIRM_HEADER: confirm} if confirm else {}
    return client.post(f"{BASE}/merchants/{merchant}/availability/{kind}/{entity}", json=body, headers=headers)


def test_route_reactivates_for_an_admin_with_the_confirmation_header(portal, monkeypatch):
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    install(monkeypatch, env)
    response = post(http("admin"), {"action": "reactivate", "scope": "all", "catalogId": CATALOG})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["outcome"] == "confirmed" and data["after"]["availability"] == "available"


def test_route_refuses_without_admin_or_confirmation_before_touching_ifood(portal, monkeypatch):
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    install(monkeypatch, env)
    body = {"action": "reactivate", "scope": "all"}
    assert post(http(None), body).status_code == 401
    assert post(http("franchise"), body).status_code == 403
    assert post(http("admin"), body, confirm=None).status_code == 403
    assert post(http("admin"), body, confirm=OTHER_MERCHANT).status_code == 403
    assert env.fake.calls == []


def test_route_blocks_writes_in_production(portal, monkeypatch):
    env = build_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)
    install(monkeypatch, env, stage="production")
    response = post(http("admin"), {"action": "reactivate", "scope": "all"})
    assert response.status_code == 403 and response.json()["detail"]["code"] == "not_allowed"
    assert env.fake.calls == []
