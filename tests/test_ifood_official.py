"""Integração oficial iFood (somente leitura): tudo offline, com httpx.MockTransport e dados fictícios."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main_module
from backend.ifood_api import availability as av
from backend.ifood_api import events as ifood_events
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.auth import AccessToken
from backend.ifood_api.config import IFoodConfigError, IFoodSettings, load_settings
from backend.ifood_api.errors import IFoodError
from backend.ifood_api.runtime import IFoodRuntime
from backend.ifood_api.transport import Transport, parse_retry_after
from backend.ifood_api.writes import WriteIntent, authorize_write

CID, SECRET = "client-id-ficticio", "client-secret-ficticio-NAO-VAZAR"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.token-ficticio-NAO-VAZAR.assinatura-ficticia"
M1 = "6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b"
M2 = "11111111-2222-4333-8444-555555555555"
CAT = "cat-1"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("Teste tentou usar a rede real.")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    monkeypatch.delenv("IFOOD_ALLOWED_MERCHANT_IDS", raising=False)
    monkeypatch.delenv("IFOOD_TEST_MERCHANT_ID", raising=False)
    rt_mod.set_runtime(None)
    yield
    rt_mod.set_runtime(None)


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def make(handler, **overrides):
    settings = IFoodSettings(client_id=CID, client_secret=SECRET, backoff_base=0.5, backoff_max=8.0, snapshot_ttl=30.0, **overrides)
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)

    client = httpx.AsyncClient(base_url=settings.base_url, transport=httpx.MockTransport(handler))
    transport = Transport(settings, client=client, sleep=sleep, jitter=lambda: 1.0)
    rt = IFoodRuntime(settings, transport=transport)
    clock = Clock()
    rt.tokens._clock = clock
    return rt, sleeps, clock


def token_ok(expires=3600):
    return httpx.Response(200, json={"accessToken": TOKEN, "type": "bearer", "expiresIn": expires})


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ autenticação
def test_token_client_credentials_form_cached_and_renewed_on_expiry():
    calls = []

    def handler(req):
        calls.append(req)
        return token_ok(3600)

    async def scenario():
        rt, _, clock = make(handler)
        a = await rt.tokens.get()
        b = await rt.tokens.get()
        assert a is b and len(calls) == 1
        body = calls[0].content.decode()
        assert "grantType=client_credentials" in body and f"clientId={CID}" in body
        assert calls[0].url.path == "/authentication/v1.0/oauth/token"
        assert calls[0].headers["content-type"].startswith("application/x-www-form-urlencoded")
        clock.now += 3600 - 60                                   # dentro da folga de renovação
        await rt.tokens.get()
        assert len(calls) == 2
    run(scenario())


def test_concurrent_callers_trigger_a_single_token_request():
    calls = []

    async def scenario():
        async def handler_async(req):
            calls.append(1)
            await asyncio.sleep(0.01)
            return token_ok()
        rt, _, _ = make(lambda r: token_ok())
        rt.transport._client = httpx.AsyncClient(base_url=rt.settings.base_url, transport=httpx.MockTransport(handler_async))
        await asyncio.gather(*[rt.tokens.get() for _ in range(8)])
        assert len(calls) == 1
    run(scenario())


def test_short_expires_in_is_honoured_and_never_born_expired():
    async def scenario():
        rt, _, clock = make(lambda r: token_ok(90))
        first = await rt.tokens.get()
        assert first.expires_in == 90
        assert (await rt.tokens.get()) is first                  # margem limitada a 1/4 do TTL
    run(scenario())


def test_rejected_credentials_never_echo_secrets_and_not_cached():
    def handler(req):
        return httpx.Response(401, json={"message": f"clientId {CID} secret {SECRET} inválidos"})

    async def scenario():
        rt, _, _ = make(handler)
        with pytest.raises(IFoodError) as exc:
            await rt.tokens.get()
        assert exc.value.kind == "auth" and exc.value.http_status == 502        # nunca 401 para o navegador
        assert SECRET not in exc.value.message and CID not in exc.value.message
        assert rt.tokens.status()["hasToken"] is False
    run(scenario())


def test_missing_credentials_is_a_config_error_without_network():
    async def scenario():
        settings = IFoodSettings()
        rt = IFoodRuntime(settings, transport=Transport(settings, client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: pytest.fail("não deveria chamar")))))
        with pytest.raises(IFoodError) as exc:
            await rt.tokens.get()
        assert exc.value.kind == "config" and exc.value.http_status == 503
    run(scenario())


def test_invalid_token_payload_is_rejected():
    async def scenario():
        rt, _, _ = make(lambda r: httpx.Response(200, json={"expiresIn": 100}))
        with pytest.raises(IFoodError) as exc:
            await rt.tokens.get()
        assert exc.value.kind == "invalid_response"
    run(scenario())


def test_repr_never_exposes_secrets():
    s = IFoodSettings(client_id=CID, client_secret=SECRET)
    assert SECRET not in repr(s) and CID not in repr(s)
    t = AccessToken(value=TOKEN, expires_at=1.0, expires_in=60)
    assert TOKEN not in repr(t) and TOKEN not in str(t)


# ------------------------------------------------------------------ transporte: erros, retries, rate limit
def api_handler(sequence):
    """Primeiro token; depois cada GET consome um item da sequência (callable ou Response)."""
    seq = list(sequence)

    def handler(req):
        if req.url.path.endswith("/oauth/token"):
            return token_ok()
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    return handler


def test_401_renews_token_once_and_repeats_request():
    state = {"api": 0, "tokens": 0}

    def handler(req):
        if req.url.path.endswith("/oauth/token"):
            state["tokens"] += 1
            return token_ok()
        state["api"] += 1
        return httpx.Response(401) if state["api"] == 1 else httpx.Response(200, json=[{"id": M1, "name": "Loja"}])

    async def scenario():
        rt, _, _ = make(handler)
        merchants = await rt.reader.list_merchants()
        assert merchants[0]["id"] == M1 and state == {"api": 2, "tokens": 2}
    run(scenario())


def test_persistent_401_becomes_auth_error():
    async def scenario():
        rt, _, _ = make(api_handler([httpx.Response(401), httpx.Response(401)]))
        with pytest.raises(IFoodError) as exc:
            await rt.reader.list_merchants()
        assert exc.value.kind == "auth"
    run(scenario())


def test_5xx_retried_with_exponential_backoff_then_success():
    async def scenario():
        rt, sleeps, _ = make(api_handler([httpx.Response(503), httpx.Response(502), httpx.Response(200, json=[])]))
        assert await rt.reader.list_merchants() == []
        assert sleeps == [0.5, 1.0]
    run(scenario())


def test_429_honours_retry_after_and_exhaustion_reports_rate_limited():
    async def scenario():
        rt, sleeps, _ = make(api_handler([httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json=[])]))
        await rt.reader.list_merchants()
        assert sleeps == [2.0]
        rt2, sleeps2, _ = make(api_handler([httpx.Response(429, headers={"Retry-After": "120"})]))
        with pytest.raises(IFoodError) as exc:                    # espera longa demais: não bloqueia a função serverless
            await rt2.reader.list_merchants()
        assert exc.value.kind == "rate_limited" and exc.value.retry_after == 120 and sleeps2 == []
    run(scenario())


def test_retry_after_parsing_variants():
    assert parse_retry_after(httpx.Headers({"retry-after": "3"})) == 3
    assert parse_retry_after(httpx.Headers({"x-ratelimit-reset": "7"})) == 7
    assert parse_retry_after(httpx.Headers({"x-ratelimit-reset": "1000000010"}), now=lambda: 1000000000.0) == 10
    assert parse_retry_after(httpx.Headers({})) is None


def test_timeouts_and_network_errors_are_retried_then_mapped():
    async def scenario():
        rt, sleeps, _ = make(api_handler([httpx.ReadTimeout("x"), httpx.ConnectError("x"), httpx.ReadTimeout("x")]))
        with pytest.raises(IFoodError) as exc:
            await rt.reader.list_merchants()
        assert exc.value.kind == "timeout" and exc.value.http_status == 504 and len(sleeps) == 2
        rt2, _, _ = make(api_handler([httpx.ConnectError("x")] * 3))
        with pytest.raises(IFoodError) as exc2:
            await rt2.reader.list_merchants()
        assert exc2.value.kind == "network"
    run(scenario())


@pytest.mark.parametrize("status,kind", [(400, "bad_request"), (403, "forbidden"), (404, "not_found")])
def test_client_errors_are_not_retried(status, kind):
    async def scenario():
        rt, sleeps, _ = make(api_handler([httpx.Response(status, json={"message": "nope"})]))
        with pytest.raises(IFoodError) as exc:
            await rt.api.get("/merchant/v1.0/merchants", label="/merchant/v1.0/merchants")
        assert exc.value.kind == kind and sleeps == []
    run(scenario())


def test_logs_never_contain_credentials_or_tokens(capsys):
    async def scenario():
        rt, _, _ = make(api_handler([httpx.Response(503), httpx.Response(200, json=[{"id": M1, "name": "L"}])]))
        await rt.reader.list_merchants()
    run(scenario())
    out = capsys.readouterr().out
    assert out and all(x not in out for x in (SECRET, CID, TOKEN, "Bearer", "token-ficticio"))
    assert "ifood_http" in out and "token_issued" in out


def test_event_sink_drops_secret_named_fields_and_masks_jwt(capsys):
    ifood_events.emit("x", clientSecret="a", access_token="b", note=f"veja {TOKEN}", ok=1)
    rec = json.loads(capsys.readouterr().out)
    assert "clientSecret" not in rec and "access_token" not in rec and "[jwt]" in rec["note"] and rec["ok"] == 1


# ------------------------------------------------------------------ configuração
def test_config_rejects_foreign_or_insecure_base_url_and_bad_ids():
    for url in ("http://merchant-api.ifood.com.br", "https://evil.example.com", "https://ifood.com.br.evil.com",
                "https://merchant-api.ifood.com.br/extra"):
        with pytest.raises(IFoodConfigError):
            load_settings({"IFOOD_API_BASE_URL": url})
    with pytest.raises(IFoodConfigError):
        load_settings({"IFOOD_ALLOWED_MERCHANT_IDS": "nao-e-uuid"})
    s = load_settings({"IFOOD_ALLOWED_MERCHANT_IDS": f"{M1.upper()}, {M2}", "IFOOD_TEST_MERCHANT_ID": M1, "IFOOD_WRITES_ENABLED": "1"})
    assert s.allowed_merchants == {M1, M2} and s.base_url == "https://merchant-api.ifood.com.br" and not s.configured


def test_runtime_never_honours_legacy_manual_token(monkeypatch):
    monkeypatch.setenv("IFOOD_TOKEN", "manual-nao-deve-ser-usado")
    monkeypatch.setenv("IFOOD_AUTH_MODE", "manual")
    s = load_settings()
    assert not hasattr(s, "manual_token") and not s.configured


# ------------------------------------------------------------------ classificação
@pytest.mark.parametrize("code,kind", [
    ("ITEM_PAUSED", av.MANUAL), ("CATEGORY_PAUSED", av.MANUAL), ("OPTION_GROUP_PAUSED", av.MANUAL), ("OPTION_PAUSED", av.MANUAL),
    ("ITEM_OUT_OF_STOCK", av.TEMPORARY), ("OPTION_OUT_OF_STOCK", av.TEMPORARY),
    ("CATEGORY_HAS_VIOLATION", av.RESTRICTION), ("ITEM_PRICE_MISSING", av.RESTRICTION),
    ("OPTION_GROUP_WITHOUT_AVAILABLE_OPTIONS", av.RESTRICTION),
    ("SOMETHING_NEW_PAUSED", av.MANUAL), ("NEW_OUT_OF_STOCK_THING", av.TEMPORARY), ("TOTALMENTE_NOVO", av.RESTRICTION),
])
def test_reason_codes_are_classified_and_unknown_codes_are_preserved(code, kind):
    d = av.describe_code(code)
    assert d["kind"] == kind and d["code"] == code
    assert d["known"] == (code in av.KNOWN_CODES)


def test_primary_kind_precedence_and_empty():
    r = lambda c: av.describe_code(c)
    assert av.primary_kind([r("ITEM_OUT_OF_STOCK"), r("CATEGORY_PAUSED")]) == av.MANUAL
    assert av.primary_kind([r("ITEM_PRICE_MISSING"), r("ITEM_OUT_OF_STOCK")]) == av.TEMPORARY
    assert av.primary_kind([]) == av.AVAILABLE


# ------------------------------------------------------------------ leitura: lojas, catálogo
def catalog_handler(*, unsellable="ok", products="ok"):
    def handler(req):
        p = req.url.path
        if p.endswith("/oauth/token"):
            return token_ok()
        if p == "/merchant/v1.0/merchants":
            page = int(req.url.params.get("page", "1"))
            return httpx.Response(200, json=[{"id": M1, "name": "Loja Teste", "corporateName": "Loja Teste LTDA"},
                                             {"id": M2, "name": "Outra Loja"}] if page == 1 else [])
        if p == f"/merchant/v1.0/merchants/{M1}":
            return httpx.Response(200, json={"id": M1, "name": "Loja Teste"})
        if p == f"/merchant/v1.0/merchants/{M1}/status":
            return httpx.Response(200, json=[{"operation": "DELIVERY", "state": {"state": "OK"}}])
        if p == f"/merchant/v1.0/merchants/{M1}/interruptions":
            return httpx.Response(200, json=[{"id": "i1", "description": "Falta de gás", "start": "2026-12-02T10:00:00", "end": "2026-12-02T12:00:00"}])
        if p == f"/catalog/v2.0/merchants/{M1}/catalogs":
            return httpx.Response(200, json=[{"catalogId": "other", "context": ["WHITELABEL"]}, {"catalogId": CAT, "context": ["DEFAULT"], "status": "AVAILABLE"}])
        if p == f"/catalog/v2.0/merchants/{M1}/catalogs/{CAT}/categories":
            assert req.url.params["includeItems"] == "true" and "include_items" not in req.url.params   # `include_items` é deprecated
            return httpx.Response(200, json=[
                {"id": "c1", "name": "Pratos", "status": "AVAILABLE", "items": [
                    {"id": "i-ok", "productId": "p-ok", "status": "AVAILABLE", "price": {"value": 30}},
                    {"id": "i-pause", "productId": "p-pause", "status": "UNAVAILABLE", "price": {"value": 25.5}},
                    {"id": "i-stock", "productId": "p-stock", "status": "UNAVAILABLE", "price": {"value": 10},
                     "optionGroups": [{"id": "g1", "name": "Molhos", "status": "AVAILABLE", "options": [
                         {"id": "o1", "productId": "po1", "status": "AVAILABLE", "price": {"value": 1}},
                         {"id": "o2", "productId": "po2", "status": "UNAVAILABLE", "price": {"value": 2}}]}]},
                    {"id": "i-channel", "productId": "p-ch", "name": "Com nome embutido", "status": "AVAILABLE", "price": {"value": 9},
                     "contextModifiers": [{"catalogContext": "DEFAULT", "status": "AVAILABLE", "price": {"value": 9}},
                                          {"catalogContext": "WHITELABEL", "status": "UNAVAILABLE"}]},
                    {"id": "i-noprice", "productId": "p-np", "status": "AVAILABLE"}]},
                {"id": "c2", "name": "Bebidas", "status": "UNAVAILABLE", "items": [
                    {"id": "i-cat", "productId": "p-cat", "status": "AVAILABLE", "price": {"value": 7}}]}])
        if p == f"/catalog/v2.0/merchants/{M1}/catalogs/{CAT}/unsellableItems":
            if unsellable == "404":
                return httpx.Response(404, json={"message": "no route"})
            return httpx.Response(200, json={"categories": [
                {"id": "c1", "name": "Pratos", "restrictions": [], "unsellableItems": [
                    {"id": "i-pause", "restrictions": ["ITEM_PAUSED"]},
                    {"id": "i-stock", "restrictions": [{"code": "ITEM_OUT_OF_STOCK"}]},
                    {"id": "i-noprice", "restrictions": ["ITEM_PRICE_MISSING", "RESTRICAO_NOVA"]}]},
                {"id": "c2", "name": "Bebidas", "restrictions": ["CATEGORY_PAUSED"], "unsellableItems": [
                    {"id": "i-cat", "restrictions": ["ITEM_PAUSED"]}]}]})
        if p == f"/catalog/v2.0/merchants/{M1}/products":
            return httpx.Response(200, json=[{"id": "p-ok", "name": "Risoto"}, {"id": "p-pause", "name": "Lasanha"},
                                             {"id": "p-stock", "name": "Pizza"}, {"id": "p-np", "name": "Sem preço"},
                                             {"id": "p-cat", "name": "Suco"}])
        return httpx.Response(404, json={"message": "não mockado"})
    return handler


def test_list_merchants_paginates_and_applies_allowlist():
    async def scenario():
        rt, _, _ = make(catalog_handler())
        assert {m["id"] for m in await rt.reader.list_merchants()} == {M1, M2}
        rt2, _, _ = make(catalog_handler(), allowed_merchants=frozenset({M1}))
        assert [m["id"] for m in await rt2.reader.list_merchants()] == [M1]
    run(scenario())


def test_merchant_overview_flags_store_interruption_as_temporary():
    async def scenario():
        rt, _, _ = make(catalog_handler())
        ov = await rt.reader.merchant_overview(M1)
        assert ov["status"] and ov["storeReasons"][0]["kind"] == av.TEMPORARY and ov["storeReasons"][0]["scope"] == "store"
        assert ov["warnings"] == []
    run(scenario())


def test_catalog_snapshot_separates_manual_temporary_and_restrictions():
    async def scenario():
        rt, _, _ = make(catalog_handler())
        snap = await rt.reader.catalog_snapshot(M1)
        assert snap["catalog"]["catalogId"] == CAT                          # escolheu o catálogo DEFAULT
        by_id = {i["id"]: i for i in snap["items"]}
        assert by_id["i-ok"]["availability"] == av.AVAILABLE and by_id["i-ok"]["name"] == "Risoto"
        assert by_id["i-pause"]["availability"] == av.MANUAL and by_id["i-pause"]["price"] == 25.5
        assert by_id["i-stock"]["availability"] == av.TEMPORARY
        assert by_id["i-stock"]["optionGroups"][0]["pausedOptions"] == 1
        assert by_id["i-noprice"]["availability"] == av.RESTRICTION
        assert {r["code"]: r["known"] for r in by_id["i-noprice"]["reasons"]} == {"ITEM_PRICE_MISSING": True, "RESTRICAO_NOVA": False}
        assert by_id["i-cat"]["availability"] == av.MANUAL
        assert {r["code"] for r in by_id["i-cat"]["reasons"]} == {"ITEM_PAUSED", "CATEGORY_PAUSED"}
        assert by_id["i-channel"]["available"] is True and by_id["i-channel"]["partialContexts"] is True
        assert by_id["i-channel"]["name"] == "Com nome embutido"
        s = snap["summary"]
        assert s["items"] == 6 and s["unavailableItems"] == 4 and s["pausedOptions"] == 1 and s["itemsWithChannelDivergence"] == 1
        assert s["byAvailability"] == {"available": 2, "manual_pause": 2, "temporary": 1, "restriction": 1, "unexplained": 0, "unknown": 0}
    run(scenario())


def test_snapshot_without_unsellable_list_uses_status_but_never_presumes_manual_pause():
    """Sem `unsellableItems` só há o `status`: indisponibilidade CONFIRMADA, mas com motivo desconhecido (não é "pausa manual")."""
    async def scenario():
        rt, _, _ = make(catalog_handler(unsellable="404"))
        snap = await rt.reader.catalog_snapshot(M1)
        by_id = {i["id"]: i for i in snap["items"]}
        assert by_id["i-pause"]["availability"] == av.UNEXPLAINED and by_id["i-pause"]["reasonsSource"] == "status"
        assert [r["code"] for r in by_id["i-pause"]["reasons"]] == ["ITEM_STATUS_UNAVAILABLE"]
        assert by_id["i-cat"]["availability"] == av.UNEXPLAINED                       # categoria UNAVAILABLE, item AVAILABLE
        assert [r["code"] for r in by_id["i-cat"]["reasons"]] == ["CATEGORY_STATUS_UNAVAILABLE"]
        assert by_id["i-ok"]["availability"] == av.AVAILABLE and by_id["i-noprice"]["availability"] == av.AVAILABLE
        assert not any(i["availability"] == av.MANUAL for i in snap["items"])
        assert any("unsellableItems" in w for w in snap["warnings"])
    run(scenario())


def test_snapshot_cache_respects_ttl_and_refresh():
    hits = {"cats": 0}
    base = catalog_handler()

    def handler(req):
        if req.url.path.endswith("/categories"):
            hits["cats"] += 1
        return base(req)

    async def scenario():
        rt, _, _ = make(handler)
        clock = Clock()
        rt.reader._clock = clock
        a = await rt.reader.catalog_snapshot(M1)
        b = await rt.reader.catalog_snapshot(M1)
        assert a["cached"] is False and b["cached"] is True and hits["cats"] == 1
        await rt.reader.catalog_snapshot(M1, refresh=True)
        assert hits["cats"] == 2
        clock.now += 31
        await rt.reader.catalog_snapshot(M1)
        assert hits["cats"] == 3
    run(scenario())


def test_unknown_catalog_and_ids_are_validated_before_any_request():
    async def scenario():
        rt, _, _ = make(catalog_handler())
        with pytest.raises(IFoodError) as exc:
            await rt.reader.catalog_snapshot(M1, catalog_id="inexistente")
        assert exc.value.kind == "not_found"
        calls = []
        rt2, _, _ = make(lambda r: calls.append(r) or token_ok())
        for bad in ("../../admin", "nao-uuid", f"{M1}/x", ""):
            with pytest.raises(IFoodError) as e2:
                await rt2.reader.catalog_snapshot(bad)
            assert e2.value.kind == "bad_request"
        with pytest.raises(IFoodError):
            rt2.api.seg("a/b")
        assert calls == []
        rt3, _, _ = make(catalog_handler(), allowed_merchants=frozenset({M2}))
        with pytest.raises(IFoodError) as e3:
            await rt3.reader.catalog_snapshot(M1)
        assert e3.value.kind == "not_allowed"
    run(scenario())


def test_snapshot_rows_use_portal_layout_without_replacing_the_source():
    from backend.ifood_api.service import snapshot_rows
    from backend.catalog import CSV_HEADERS

    async def scenario():
        rt, _, _ = make(catalog_handler())
        rows = snapshot_rows(await rt.reader.catalog_snapshot(M1), "Loja Teste")
        assert set(CSV_HEADERS) - {"data"} <= set(rows[0])
        assert {r["status"] for r in rows} == {"Ativo", "Pausado"}
    run(scenario())


# ------------------------------------------------------------------ escrita futura: guarda desligada
def test_write_guard_blocks_by_default_and_requires_allowlist_and_permission():
    base = IFoodSettings(client_id=CID, client_secret=SECRET)
    intent = WriteIntent("u1", "item.pause", M1, "i-ok")
    with pytest.raises(IFoodError):
        authorize_write(base, intent, actor_can=True)
    on = IFoodSettings(writes_enabled=True)
    with pytest.raises(IFoodError):
        authorize_write(on, intent, actor_can=True)                       # sem lista de lojas
    on2 = IFoodSettings(writes_enabled=True, allowed_merchants=frozenset({M2}))
    with pytest.raises(IFoodError):
        authorize_write(on2, intent, actor_can=True)                      # loja fora da lista
    on3 = IFoodSettings(writes_enabled=True, allowed_merchants=frozenset({M1}))
    with pytest.raises(IFoodError):
        authorize_write(on3, intent, actor_can=False)
    authorize_write(on3, intent, actor_can=True)


# ------------------------------------------------------------------ rotas HTTP
class _Forbidden:
    def __getattr__(self, name):
        raise AssertionError(f"iFood não deveria ser tocado ({name})")


def http(role):
    c = TestClient(main_module.app)
    if role:
        c.cookies.set(main_module.SESSION_COOKIE, main_module._create_session(role))
    return c


@pytest.fixture
def session_env(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "segredo-de-teste-ficticio-com-mais-de-trinta-e-dois-caracteres")
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")


PATHS = ["/status", "/auth-check", "/merchants", f"/merchants/{M1}", f"/merchants/{M1}/catalogs", f"/merchants/{M1}/catalog"]


@pytest.mark.parametrize("path", PATHS)
def test_routes_require_admin_before_touching_ifood(session_env, monkeypatch, path):
    monkeypatch.setattr(rt_mod, "get_runtime", lambda: _Forbidden())
    assert http(None).get("/api/ifood/official" + path).status_code == 401
    assert http("franchise").get("/api/ifood/official" + path).status_code == 403


def test_admin_flow_returns_normalized_data_and_never_a_token(session_env):
    rt, _, _ = make(catalog_handler())
    rt_mod.set_runtime(rt)
    admin = http("admin")
    st = admin.get("/api/ifood/official/status")
    assert st.status_code == 200 and st.json()["configured"] and st.json()["mode"] == "read_only"
    assert st.headers["cache-control"] == "no-store"
    chk = admin.get("/api/ifood/official/auth-check").json()
    assert chk["connected"] is True and chk["expiresIn"] == 3600 and "accessToken" not in chk
    assert {m["id"] for m in admin.get("/api/ifood/official/merchants").json()["merchants"]} == {M1, M2}
    snap = admin.get(f"/api/ifood/official/merchants/{M1}/catalog?onlyUnavailable=true").json()
    assert snap["items"] and all(i["availability"] != "available" for i in snap["items"])
    assert admin.get(f"/api/ifood/official/merchants/{M1}/catalogs").json()["catalogs"][0]["catalogId"]
    blob = json.dumps([chk, st.json(), snap])
    assert TOKEN not in blob and SECRET not in blob and "Bearer" not in blob


def test_route_error_mapping_does_not_leak_upstream_status_to_the_browser(session_env):
    rt, _, _ = make(lambda r: httpx.Response(401, json={"message": f"credencial {SECRET}"}))
    rt_mod.set_runtime(rt)
    r = http("admin").get("/api/ifood/official/auth-check")
    assert r.status_code == 502 and r.json()["detail"]["code"] == "auth" and SECRET not in r.text
    assert http("admin").get("/api/ifood/official/merchants/nao-uuid").status_code == 502  # id inválido -> bad_request
    rt2, _, _ = make(api_handler([httpx.Response(429, headers={"Retry-After": "90"})]))
    rt_mod.set_runtime(rt2)
    r2 = http("admin").get("/api/ifood/official/merchants")
    assert r2.status_code == 429 and r2.headers["retry-after"] == "90"
    rt_mod.set_runtime(None)
    r3 = http("admin").get("/api/ifood/official/auth-check")                  # sem credenciais no ambiente
    assert r3.status_code == 503 and r3.json()["detail"]["code"] == "config"


def test_legacy_routes_and_app_keep_working(session_env, monkeypatch):
    assert http(None).get("/api/ifood/auth").status_code == 401
    assert http("franchise").get("/api/ifood/auth").status_code == 403
    assert http(None).get("/api/health").status_code == 200


# ------------------------------------------------------------------ script de validação (offline)
def test_validation_script_runs_offline_without_leaking_secrets(monkeypatch, capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("validar", Path(main_module.__file__).resolve().parents[1] / "scripts" / "validar_ifood_oficial.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rt, _, _ = make(catalog_handler())
    monkeypatch.setattr(mod, "get_runtime", lambda: rt)

    class Args:
        merchant_id = None
        shape = True
        json = None
    assert asyncio.run(mod.validate(Args)) == 0
    out = capsys.readouterr().out
    assert "Reuso em cache: OK" in out and "manual_pause" in out and "Concluído" in out
    assert all(x not in out for x in (SECRET, CID, TOKEN))
    shape_lines = [l for l in out.splitlines() if "estrutura" in l]
    assert len(shape_lines) >= 4 and not any(n in l for l in shape_lines for n in ("Lasanha", "Risoto", "Falta de gás", M1))
