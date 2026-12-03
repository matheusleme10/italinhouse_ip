"""Agenda de disponibilidade do produto (`item.shifts`): contrato, validação local, PATCH só com `shifts`, conferência por leitura
posterior, preservação de preço/status/adicionais, travas, auditoria, fila por item e rota administrativa.

Contrato (OpenAPI Catalog v2.0): `PATCH /items/{itemId}` é JSON Merge Patch; `Shift` = startTime, endTime e monday…sunday, todos
obrigatórios. O que a documentação não diz (virada de meia-noite, sobreposição, máximo, como limpar, datas especiais) são REGRAS
DO PORTAL, testadas aqui como recusas locais. Tudo offline: iFood simulado com estado.
"""
from __future__ import annotations

import asyncio
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from ifood_support import BASE_CAT, OTHER_MERCHANT, TEST_MERCHANT, FakeClock, MemoryStore, make_runtime
from test_ifood_availability_actions import AVAILABLE, CATALOG, CTX, ITEM, OPTION, UNAVAILABLE, build_env, seed

import backend.main as main_module
from backend.ifood_api import catalog_model as model
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api import schedule_ops as sched
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.concurrency import ENTITY_LOCKS
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.homologation import CONFIRM_HEADER, Homologation, WriteContext

ALL_WEEK = {d: True for d in model.SHIFT_DAYS}
WEEKDAYS = {d: d in ("monday", "tuesday", "wednesday", "thursday", "friday") for d in model.SHIFT_DAYS}
WEEKEND = {d: d in ("saturday", "sunday") for d in model.SHIFT_DAYS}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("Teste tentou usar a rede real.")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    rt_mod.set_runtime(None)
    yield
    rt_mod.set_runtime(None)
    assert ENTITY_LOCKS.size() == 0


def run(coro):
    return asyncio.run(coro)


def shift(start="11:00", end="15:00", days=WEEKDAYS):
    return {"startTime": start, "endTime": end, **days}


def schedule(env, shifts, *, item=ITEM, ctx=CTX, merchant=TEST_MERCHANT):
    return run(env.svc.set_item_schedule(ctx, merchant, item, {"shifts": shifts}))


def item_writes(env):
    return [c for c in env.fake.writes() if c.method == "PATCH" and c.path == f"{BASE_CAT}/items/{ITEM}"]


def other_writes(env):
    return [c for c in env.fake.writes() if not (c.method == "PATCH" and c.path == f"{BASE_CAT}/items/{ITEM}")]


def rich_item(env, **kwargs):
    """Item com preço, adicional e modificador do canal — tudo o que a agenda NÃO pode tocar."""
    stored = seed(env.store, root=AVAILABLE, default=AVAILABLE, option=(AVAILABLE, AVAILABLE), **kwargs)
    stored["item"]["index"] = 3
    return stored


# ====================================================================== validação local (nada inválido vai ao iFood)
def test_body_has_only_shifts_with_the_documented_fields_and_hhmm_times():
    body = model.item_schedule_body(ITEM, {"shifts": [shift(), shift("18:00", "23:59", WEEKEND)]})
    assert list(body) == ["shifts"]                                                     # nunca preço, status, adicionais…
    assert body["shifts"][0] == {"startTime": "11:00", "endTime": "15:00", **WEEKDAYS}
    assert all(set(s) == set(model.SHIFT_FIELDS) for s in body["shifts"])


def test_the_official_sample_value_is_accepted_all_day_all_week():
    assert model.item_schedule_body(ITEM, {"shifts": [shift("00:00", "23:59", ALL_WEEK)]})["shifts"] == [shift("00:00", "23:59", ALL_WEEK)]


def test_touching_shifts_and_the_same_hours_on_different_days_are_allowed():
    body = model.item_schedule_body(ITEM, {"shifts": [shift("11:00", "15:00"), shift("15:00", "18:00"), shift("11:00", "15:00", WEEKEND)]})
    assert len(body["shifts"]) == 3


@pytest.mark.parametrize("payload, field", [
    ({}, "shifts"),
    ({"shifts": []}, "shifts"),                                                           # limpar a agenda não é documentado
    ({"shifts": "11:00"}, "shifts"),
    ({"shifts": [shift()] * (model.MAX_SHIFTS + 1)}, "shifts"),
    ({"shifts": [shift("9:00", "15:00")]}, "shifts[0].startTime"),
    ({"shifts": [shift("11:00:00", "15:00")]}, "shifts[0].startTime"),                  # só HH:mm é o formato documentado
    ({"shifts": [shift("11:00", "24:00")]}, "shifts[0].endTime"),
    ({"shifts": [shift("11:60", "15:00")]}, "shifts[0].startTime"),
    ({"shifts": [shift(15, "16:00")]}, "shifts[0].startTime"),
    ({"shifts": [shift("15:00", "15:00")]}, "shifts[0].endTime"),                       # fim == início
    ({"shifts": [shift("22:00", "02:00")]}, "shifts[0].endTime"),                       # virada de meia-noite não é documentada
    ({"shifts": [shift(days={d: False for d in model.SHIFT_DAYS})]}, "shifts[0].days"),  # nenhum dia
    ({"shifts": [{"startTime": "11:00", "endTime": "15:00", "monday": True}]}, "shifts[0].tuesday"),   # campo obrigatório ausente
    ({"shifts": [{**shift(), "monday": "true"}]}, "shifts[0].monday"),
    ({"shifts": [{**shift(), "date": "2026-12-25"}]}, "shifts[0].date"),                # data especial: NÃO existe no contrato
    ({"shifts": [{**shift(), "price": {"value": 1}}]}, "shifts[0].price"),
    ({"shifts": [shift("11:00", "15:00"), shift("14:00", "16:00")]}, "shifts[1].startTime"),   # sobreposição no mesmo dia
    ({"shifts": ["x"]}, "shifts[0]"),
])
def test_invalid_schedules_are_refused_locally_with_the_field_named(payload, field):
    with pytest.raises(IFoodError) as caught:
        model.item_schedule_body(ITEM, payload)
    assert caught.value.kind == "validation" and field in caught.value.fields


def test_item_id_must_be_uuid_v4_and_a_non_object_body_is_refused():
    with pytest.raises(IFoodError) as caught:
        model.item_schedule_body("nao-e-uuid", {"shifts": [shift()]})
    assert "itemId" in caught.value.fields
    with pytest.raises(IFoodError):
        model.item_schedule_body(ITEM, ["shifts"])


def test_shifts_view_normalizes_for_comparison_without_inventing_anything():
    assert model.shifts_view(None) is None and model.shifts_view([]) == [] and model.shifts_view("x") is None
    assert model.shifts_view([{"startTime": "11:00:00", "endTime": "15:00:00", **WEEKDAYS}]) == [shift()]            # segundos "00" tolerados na leitura
    assert model.shifts_view([{"startTime": "11:00:30", "endTime": "15:00", **WEEKDAYS}]) is None                      # formato desconhecido ≠ chute
    a, b = shift("11:00", "15:00"), shift("18:00", "22:00", WEEKEND)
    assert model.shifts_view([b, a]) == model.shifts_view([a, b])                                                       # a ordem não importa
    assert model.shifts_view([{"startTime": "11:00", "endTime": "15:00", "monday": True}])[0]["tuesday"] is False       # dia ausente na leitura = false


# ====================================================================== a escrita: só `shifts`, com conferência por leitura posterior
def test_schedule_patches_the_item_endpoint_with_only_shifts_and_is_confirmed_by_a_later_read():
    env = build_env()
    rich_item(env)
    wanted = [shift("11:00", "15:00"), shift("18:00", "23:00", WEEKEND)]
    result = schedule(env, wanted)
    [sent] = item_writes(env)
    assert sent.method == "PATCH" and sent.path == f"{BASE_CAT}/items/{ITEM}"
    assert sent.body == {"shifts": wanted}                                              # corpo = SOMENTE shifts
    assert other_writes(env) == []                                                      # nenhuma outra escrita (nem PUT, nem preço/status)
    assert result["outcome"] == "confirmed" and result["ok"] is True and result["wrote"] is True and result["tone"] == "ok"
    verification = result["technical"]["verification"]
    assert verification["confirmed"] is True and verification["withinLimit"] is True and verification["accepted"]["ok"] is True
    assert verification["checks"][0]["field"] == "shifts" and verification["integrity"]["ok"] is True
    assert result["after"]["shifts"] == model.shifts_view(wanted) and result["before"]["shifts"] is None
    assert result["propagation"]["confirmed"] is True and "conferida" in result["message"]


def test_the_schedule_never_overwrites_price_status_addons_or_channel_modifiers():
    env = build_env()
    stored = rich_item(env)
    before = copy.deepcopy(stored)
    schedule(env, [shift()])
    after = env.store.items[ITEM]
    shifts = after["item"].pop("shifts")
    assert shifts == [shift()]
    assert after == before                                                              # preço, status, índice, categoria, modificadores, adicionais, produtos: idênticos
    assert after["item"]["price"] == {"value": 39.9} and after["options"][0]["price"] == {"value": 4.5}


def test_replacing_an_existing_schedule_replaces_the_whole_list_and_leaves_the_rest_alone():
    env = build_env()
    stored = rich_item(env)
    stored["item"]["shifts"] = [shift("08:00", "10:00"), shift("12:00", "14:00", WEEKEND)]
    result = schedule(env, [shift("11:00", "15:00")])
    assert env.store.items[ITEM]["item"]["shifts"] == [shift("11:00", "15:00")]
    assert result["before"]["shifts"] and len(result["before"]["shifts"]) == 2 and result["outcome"] == "confirmed"


def test_same_schedule_sends_nothing_even_when_order_or_seconds_differ():
    env = build_env()
    stored = rich_item(env)
    a, b = shift("11:00", "15:00"), shift("18:00", "22:00", WEEKEND)
    stored["item"]["shifts"] = [{**b, "startTime": "18:00:00", "endTime": "22:00:00"}, a]
    result = schedule(env, [a, b])
    assert result["outcome"] == "unchanged" and result["wrote"] is False and result["ok"] is True and result["tone"] == "ok"
    assert env.fake.writes() == [] and "Nada foi enviado" in result["message"]


def test_slow_propagation_inside_the_window_is_confirmed_with_the_time_measured():
    env = build_env(lag=2)
    rich_item(env)
    result = schedule(env, [shift()])
    verification = result["technical"]["verification"]
    assert result["outcome"] == "confirmed" and verification["attempts"] == 3 and verification["withinLimit"] is True
    assert 0 < result["propagation"]["propagationMs"] <= 2000


def test_when_the_read_never_shows_the_schedule_the_result_is_not_confirmed_and_the_window_is_not_widened():
    env = build_env(lag=50)
    rich_item(env)
    result = schedule(env, [shift()])
    verification = result["technical"]["verification"]
    assert result["outcome"] == "not_confirmed" and result["ok"] is False and result["tone"] == "bad" and result["wrote"] is True
    assert verification["confirmed"] is False and verification["verdict"] == "not_confirmed" and verification["lateRead"] is True
    assert verification["windowMs"] <= 2000                                             # a janela de 2 s não é ampliada
    assert "não considere a agenda aplicada" in result["message"].lower()


def test_an_unreadable_item_after_the_patch_is_reported_as_unverified():
    env = build_env()
    rich_item(env)
    calls = {"n": 0}
    original = env.store._flat

    def flaky(call, m):
        calls["n"] += 1
        return original(call, m) if calls["n"] == 1 else httpx.Response(500, json={"code": "Internal", "message": "falha"})

    env.fake.patterns = [(mth, rx, flaky if rx.pattern.endswith("/flat") and mth == "GET" else h) for mth, rx, h in env.fake.patterns]
    result = schedule(env, [shift()])
    assert result["outcome"] == "unverified" and result["ok"] is False and result["tone"] == "warn"
    assert result["technical"]["verification"]["verdict"] == "unreadable"


def test_if_the_ifood_side_changes_other_fields_the_result_is_altered_and_names_them():
    env = build_env()
    rich_item(env)
    env.store.merge_hook = lambda item: item.__setitem__("price", {"value": 99.0})      # iFood (ou outra pessoa) mexeu no preço junto
    result = schedule(env, [shift()])
    assert result["outcome"] == "altered" and result["ok"] is False and result["tone"] == "bad"
    assert result["integrity"] == {"ok": False, "changed": ["item.price"]}
    assert "item.price" in result["message"] and "somente a agenda" in result["message"]
    assert result["technical"]["verification"]["integrity"]["changed"] == ["item.price"]
    assert item_writes(env)[0].body == {"shifts": [shift()]}                            # o portal NÃO enviou o preço


def test_integrity_compares_the_stable_fields_only():
    flat = {"item": {"id": "x", "price": {"value": 1}, "status": "AVAILABLE", "shifts": [], "modifiedAt": "1"}, "options": [], "optionGroups": [], "products": []}
    again = copy.deepcopy(flat)
    again["item"]["shifts"] = [shift()]
    again["item"]["modifiedAt"] = "2"                                                    # campo volátil fora do contrato
    assert model.schedule_integrity_diff(model.schedule_integrity(flat), model.schedule_integrity(again)) == []
    again["options"] = [{"id": "o"}]
    again["item"]["contextModifiers"] = [{"catalogContext": "DEFAULT", "status": "UNAVAILABLE"}]
    assert model.schedule_integrity_diff(model.schedule_integrity(flat), model.schedule_integrity(again)) == ["item.contextModifiers", "options"]


def test_unknown_item_is_reported_as_not_found_and_nothing_is_written():
    env = build_env()
    with pytest.raises(IFoodError) as caught:
        schedule(env, [shift()])
    assert caught.value.kind == "not_found" and env.fake.writes() == []


def test_the_schedule_does_not_change_the_availability_classification():
    """O portal não inventa 'fechado por agenda': o status/`unsellableItems` continuam sendo a única fonte da disponibilidade."""
    env = build_env()
    rich_item(env)
    rich_before = run(env.rt.reader.catalog_snapshot(TEST_MERCHANT, catalog_id=CATALOG, refresh=True))["items"][0]
    schedule(env, [shift("00:00", "00:01")])
    rich_after = run(env.rt.reader.catalog_snapshot(TEST_MERCHANT, catalog_id=CATALOG, refresh=True))["items"][0]
    assert rich_before["shifts"] is None and rich_after["shifts"] == [shift("00:00", "00:01")]
    keys = ("availability", "available", "status", "rootStatus", "reasons", "contexts", "price")
    assert {k: rich_before[k] for k in keys} == {k: rich_after[k] for k in keys}


# ====================================================================== travas, auditoria e fila
@pytest.mark.parametrize("kwargs, expected", [
    ({"writes": False}, "not_allowed"),
    ({"stage": "production"}, "not_allowed"),
    ({"stage": "staging"}, "not_allowed"),
])
def test_write_locks_block_the_schedule_before_any_call(kwargs, expected):
    env = build_env(**kwargs)
    rich_item(env)
    with pytest.raises(IFoodError) as caught:
        schedule(env, [shift()])
    assert caught.value.kind == expected and env.fake.calls == []


def test_other_merchant_missing_or_wrong_confirmation_are_blocked_before_any_call(capsys):
    env = build_env()
    rich_item(env)
    for ctx, merchant in ((CTX, OTHER_MERCHANT), (WriteContext("user:1", None), TEST_MERCHANT), (WriteContext("user:1", OTHER_MERCHANT), TEST_MERCHANT)):
        with pytest.raises(IFoodError) as caught:
            schedule(env, [shift()], ctx=ctx, merchant=merchant)
        assert caught.value.kind == "not_allowed"
    assert env.fake.calls == []
    denied = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"phase": "denied"' in line]
    assert len(denied) == 3 and {d["action"] for d in denied} == {"item.schedule"}      # as negações ficam auditadas (registro do servidor)


def test_invalid_schedule_is_refused_and_audited_without_any_call():
    env = build_env()
    rich_item(env)
    with pytest.raises(IFoodError) as caught:
        schedule(env, [shift("22:00", "02:00")])
    assert caught.value.kind == "validation" and env.fake.calls == []


def test_audit_records_the_patch_the_verification_and_the_integrity_without_secrets():
    env = build_env()
    rich_item(env)
    result = schedule(env, [shift()])
    blob = "\n".join(v.decode() for p, v in env.media.objects.items() if "ifood-audit" in p)
    assert "item.schedule" in blob and "/catalog/v2.0/merchants/{merchantId}/items/{itemId}" in blob
    assert '"startTime": "11:00"' in blob or '"startTime":"11:00"' in blob
    assert "integrity" in blob and "fieldsCompared" in blob
    for secret in ("client-secret", "NAO-VAZAR", "Bearer"):
        assert secret not in blob
    assert result["technical"]["operation"]["action"] == "item.schedule" and result["technical"]["operation"]["outcome"] == "ok"


def test_schedule_and_pause_on_the_same_item_run_one_after_the_other_and_neither_undoes_the_other():
    env = build_env()
    rich_item(env)

    async def slow(request):
        await asyncio.sleep(0.02)
        return env.fake(request)

    rt, _ = make_runtime(slow, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    clock, media = FakeClock(), MemoryStore()
    env.svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: media, wall_clock=lambda: 1_700_000_000.0),
                           stage=lambda: "preview", sleep=clock.sleep, clock=clock)

    async def both():
        return await asyncio.gather(
            env.svc.set_item_schedule(CTX, TEST_MERCHANT, ITEM, {"shifts": [shift()]}),
            env.svc.change_availability(CTX, TEST_MERCHANT, "item", ITEM, {"action": "pause", "scope": "all", "catalogId": CATALOG}))

    first, second = run(both())
    item = env.store.items[ITEM]["item"]
    assert item["shifts"] == [shift()]                                                  # a pausa não apagou a agenda…
    assert item["status"] == UNAVAILABLE                                                # …e a agenda não desfez a pausa
    assert item["price"] == {"value": 39.9}
    assert first["outcome"] == "confirmed" and second["outcome"] == "confirmed"
    assert sorted([first["technical"]["queued"], second["technical"]["queued"]]) == [False, True]


def test_two_identical_simultaneous_schedules_send_a_single_patch():
    env = build_env()
    rich_item(env)

    async def slow(request):
        await asyncio.sleep(0.02)
        return env.fake(request)

    rt, _ = make_runtime(slow, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    clock, media = FakeClock(), MemoryStore()
    env.svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: media, wall_clock=lambda: 1_700_000_000.0),
                           stage=lambda: "preview", sleep=clock.sleep, clock=clock)

    async def both():
        call = env.svc.set_item_schedule(CTX, TEST_MERCHANT, ITEM, {"shifts": [shift()]})
        return await asyncio.gather(call, env.svc.set_item_schedule(CTX, TEST_MERCHANT, ITEM, {"shifts": [shift()]}))

    results = run(both())
    assert len(item_writes(env)) == 1 and sorted(r["outcome"] for r in results) == ["confirmed", "unchanged"]


def test_outcome_helpers_cover_every_state():
    assert sched.decide(wrote=False, verification=None, changed=[]) == "unchanged"
    assert sched.decide(wrote=True, verification={"confirmed": False}, changed=[]) == "not_confirmed"
    assert sched.decide(wrote=True, verification={"confirmed": None}, changed=[]) == "unverified"
    assert sched.decide(wrote=True, verification={"confirmed": True}, changed=["options"]) == "altered"
    assert sched.decide(wrote=True, verification={"confirmed": True}, changed=[]) == "confirmed"
    assert sched.tone_for("confirmed", {"withinLimit": False}) == "warn" and sched.tone_for("altered", None) == "bad"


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
    monkeypatch.setenv("APP_ENV", stage)
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "token-ficticio-do-blob")
    monkeypatch.setattr(main_module, "_object_store", lambda: env.media)


def patch(client, body, *, merchant=TEST_MERCHANT, confirm=TEST_MERCHANT):
    headers = {CONFIRM_HEADER: confirm} if confirm else {}
    return client.patch(f"{BASE}/merchants/{merchant}/items/{ITEM}/schedule", json=body, headers=headers)


def test_route_saves_the_schedule_for_an_admin_with_the_confirmation_header(portal, monkeypatch):
    env = build_env()
    rich_item(env)
    install(monkeypatch, env)
    response = patch(http("admin"), {"shifts": [shift()]})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["outcome"] == "confirmed" and item_writes(env)[0].body == {"shifts": [shift()]}


def test_route_refuses_without_admin_confirmation_or_in_production_before_touching_ifood(portal, monkeypatch):
    env = build_env()
    rich_item(env)
    install(monkeypatch, env)
    body = {"shifts": [shift()]}
    assert patch(http(None), body).status_code == 401
    assert patch(http("franchise"), body).status_code == 403
    assert patch(http("admin"), body, confirm=None).status_code == 403
    assert patch(http("admin"), body, confirm=OTHER_MERCHANT).status_code == 403
    assert env.fake.calls == []
    install(monkeypatch, env, stage="production")
    response = patch(http("admin"), body)
    assert response.status_code == 403 and response.json()["detail"]["code"] == "not_allowed" and env.fake.calls == []


def test_route_returns_a_validation_error_with_the_fields_and_sends_nothing(portal, monkeypatch):
    env = build_env()
    rich_item(env)
    install(monkeypatch, env)
    response = patch(http("admin"), {"shifts": [shift("22:00", "02:00")]})
    assert response.status_code == 422 or response.status_code == 400
    assert "shifts[0].endTime" in json.dumps(response.json()) and env.fake.calls == []
