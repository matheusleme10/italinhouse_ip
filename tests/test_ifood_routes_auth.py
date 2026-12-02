"""A-01: /api/ifood/auth e /api/ifood/sync exigem sessão de administrador.

Tudo aqui é offline e fictício: sessões são assinadas com um SESSION_SECRET de
teste (sem passar por /api/session, que grava log de acesso), o cliente iFood é
um IFoodClient real com httpx.MockTransport (ou um dublê que falha se for
chamado), e qualquer transporte HTTP real do httpx é bloqueado. Nenhum teste
toca o iFood, o Vercel Blob ou arquivos de dados.
"""
import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.main as main_module
from backend.ifood_client import IFoodClient, Token
from backend.main import app

SECRET = "segredo-de-teste-ficticio-com-mais-de-trinta-e-dois-caracteres"
FAKE_ACCESS_TOKEN = "access-token-ficticio-NAO-VAZAR"
FAKE_CLIENT_ID = "client-id-ficticio"
FAKE_CLIENT_SECRET = "client-secret-ficticio-NAO-VAZAR"
MERCHANT_ID = "6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Garante que nada sai para a rede nem para o Blob real."""

    def blocked(*_args, **_kwargs):
        raise AssertionError("Teste tentou usar a rede real.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.delenv("IFOOD_TOKEN", raising=False)
    monkeypatch.delenv("IFOOD_AUTH_MODE", raising=False)
    monkeypatch.delenv("IFOOD_TEST_MERCHANT_ID", raising=False)


class _ForbiddenClient:
    """Dublê: qualquer uso prova que a autorização não barrou antes do iFood."""

    def __getattr__(self, name):
        raise AssertionError(f"O cliente iFood não deveria ser tocado ({name}).")


def _forbid_ifood(monkeypatch):
    monkeypatch.setattr(main_module, "client", lambda: _ForbiddenClient())


def _fake_ifood(monkeypatch, *, token_status=200):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path.endswith("/oauth/token"):
            if token_status != 200:
                return httpx.Response(
                    token_status,
                    json={"message": f"rejeitado para {FAKE_CLIENT_ID}/{FAKE_CLIENT_SECRET}"},
                )
            return httpx.Response(200, json={"accessToken": FAKE_ACCESS_TOKEN, "expiresIn": 3600})
        if path == "/merchant/v1.0/merchants":
            return httpx.Response(200, json=[{"id": MERCHANT_ID, "name": "Loja Teste", "corporateName": "Loja Teste LTDA"}])
        if path.endswith("/catalogs"):
            return httpx.Response(200, json=[{"catalogId": "cat-1"}])
        if path.endswith("/categories"):
            return httpx.Response(200, json=[{
                "name": "Bebidas",
                "items": [
                    {"name": "Suco", "status": "AVAILABLE", "price": {"value": 8}},
                    {"name": "Refri", "status": "UNAVAILABLE", "price": {"value": 6}},
                ],
            }])
        return httpx.Response(404, json={"message": "não mockado"})

    fake = IFoodClient(
        FAKE_CLIENT_ID,
        FAKE_CLIENT_SECRET,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(main_module, "client", lambda: fake)
    return calls


def _http(role: str | None) -> TestClient:
    http = TestClient(app)
    if role:
        http.cookies.set(main_module.SESSION_COOKIE, main_module._create_session(role))
    return http


ROUTES = [
    ("GET", "/api/ifood/auth", None),
    ("POST", "/api/ifood/auth", None),
    ("POST", "/api/ifood/sync", {"merchantId": MERCHANT_ID}),
]


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_anonimo_recebe_401_sem_tocar_no_ifood(monkeypatch, method, path, body):
    _forbid_ifood(monkeypatch)
    response = _http(None).request(method, path, json=body)
    assert response.status_code == 401
    assert "merchant" not in response.text.lower()


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_franqueado_recebe_403_sem_tocar_no_ifood(monkeypatch, method, path, body):
    _forbid_ifood(monkeypatch)
    response = _http("franchise").request(method, path, json=body)
    assert response.status_code == 403
    assert "merchant" not in response.text.lower()


def _signed_cookie(role: str, expires: int, secret: str = SECRET) -> str:
    """Cookie no formato real (role:expira:assinatura), assinado com `secret`."""
    payload = f"{role}:{expires}"
    signature = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}:{signature}".encode("utf-8")).decode("ascii")


def _bad_cookies() -> dict[str, str]:
    now = int(time.time())
    valid = _signed_cookie("admin", now + 3600)
    return {
        "expirado (assinatura válida)": _signed_cookie("admin", now - 5),
        "expira agora": _signed_cookie("admin", now),
        "assinatura adulterada": valid[:-4] + "AAAA",
        "assinado com outro segredo": _signed_cookie("admin", now + 3600, secret="outro-segredo-ficticio-com-mais-de-32-caracteres"),
        "papel desconhecido": _signed_cookie("superadmin", now + 3600),
        "papel potential não vale como sessão": _signed_cookie("potential", now + 3600),
        "base64 inválido": "%%%nao-e-base64%%%",
        "texto qualquer": base64.urlsafe_b64encode(b"admin").decode("ascii"),
        "campos a mais": base64.urlsafe_b64encode(b"admin:9999999999:abc:def").decode("ascii"),
        "expiração não numérica": base64.urlsafe_b64encode(b"admin:amanha:abc").decode("ascii"),
        "vazio": "",
    }


@pytest.mark.parametrize("label", list(_bad_cookies()))
@pytest.mark.parametrize("method,path,body", ROUTES)
def test_sessao_invalida_ou_expirada_e_recusada_sem_tocar_no_ifood(monkeypatch, label, method, path, body):
    _forbid_ifood(monkeypatch)
    http = TestClient(app)
    http.cookies.set(main_module.SESSION_COOKIE, _bad_cookies()[label])
    response = http.request(method, path, json=body)
    assert response.status_code == 401, label
    assert "merchant" not in response.text.lower()


def test_sessao_valida_de_admin_com_cookie_forjado_por_outro_perfil_nao_eleva_privilegio(monkeypatch):
    """Um cookie de franquia reassinado com expiração futura continua sendo só franquia."""
    _forbid_ifood(monkeypatch)
    http = TestClient(app)
    http.cookies.set(main_module.SESSION_COOKIE, _signed_cookie("franchise", int(time.time()) + 3600))
    assert http.post("/api/ifood/sync", json={"merchantId": MERCHANT_ID}).status_code == 403


def test_cookie_com_bytes_nao_ascii_e_401_e_nao_erro_500():
    """Um cliente real pode mandar bytes fora de ASCII no cookie; o servidor deve recusar com 401."""
    from starlette.requests import Request

    scope = {
        "type": "http", "method": "GET", "path": "/api/ifood/auth", "query_string": b"",
        "headers": [(b"cookie", f"{main_module.SESSION_COOKIE}=%%%não-é-base64%%%".encode("latin-1"))],
    }
    with pytest.raises(main_module.HTTPException) as raised:
        main_module.require_session(Request(scope))
    assert raised.value.status_code == 401


def test_sem_session_secret_configurado_nao_autentica_ninguem(monkeypatch):
    _forbid_ifood(monkeypatch)
    http = _http("admin")
    monkeypatch.setenv("SESSION_SECRET", "curto")
    assert http.get("/api/ifood/auth").status_code in {401, 503}


INVALID_BODIES = {
    "json inválido": {"content": b"{nope", "headers": {"content-type": "application/json"}},
    "campo ausente": {"json": {}},
    "tipo errado": {"json": {"merchantId": 123}},
    "corpo não-objeto": {"json": ["x"]},
    "sem corpo": {},
}


@pytest.mark.parametrize("label", list(INVALID_BODIES))
def test_anonimo_com_corpo_invalido_recebe_401_e_nao_422(monkeypatch, label):
    _forbid_ifood(monkeypatch)
    assert _http(None).post("/api/ifood/sync", **INVALID_BODIES[label]).status_code == 401


@pytest.mark.parametrize("label", list(INVALID_BODIES))
def test_franqueado_com_corpo_invalido_recebe_403_e_nao_422(monkeypatch, label):
    _forbid_ifood(monkeypatch)
    assert _http("franchise").post("/api/ifood/sync", **INVALID_BODIES[label]).status_code == 403


@pytest.mark.parametrize("label", list(INVALID_BODIES))
def test_admin_com_corpo_invalido_mantem_o_422_padrao_do_fastapi(monkeypatch, label):
    """Contrato preservado: o 422 do admin é idêntico ao de um parâmetro tipado."""
    _forbid_ifood(monkeypatch)
    reference = FastAPI()

    @reference.post("/ref")
    async def _ref(payload: main_module.SyncRequest):  # pragma: no cover - só serve de gabarito
        return {}

    expected = TestClient(reference).post("/ref", **INVALID_BODIES[label])
    actual = _http("admin").post("/api/ifood/sync", **INVALID_BODIES[label])

    assert expected.status_code == actual.status_code == 422
    assert actual.json() == expected.json()


def test_nada_sensivel_em_stdout_stderr_e_logs(monkeypatch, capsys, caplog):
    _fake_ifood(monkeypatch)
    http = _http("admin")
    http.get("/api/ifood/auth")
    http.post("/api/ifood/sync", json={"merchantId": MERCHANT_ID})
    _fake_ifood(monkeypatch, token_status=401)
    http.get("/api/ifood/auth")
    _forbid_ifood(monkeypatch)
    _http(None).get("/api/ifood/auth")
    _http("franchise").post("/api/ifood/sync", json={"merchantId": MERCHANT_ID})

    captured = capsys.readouterr()
    everything = captured.out + captured.err + caplog.text
    for secret in (FAKE_ACCESS_TOKEN, FAKE_CLIENT_SECRET, FAKE_CLIENT_ID, SECRET):
        assert secret not in everything


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_admin_consulta_auth_e_resposta_nao_expoe_token_nem_modo(monkeypatch, method):
    calls = _fake_ifood(monkeypatch)
    monkeypatch.setenv("IFOOD_TEST_MERCHANT_ID", MERCHANT_ID)
    response = _http("admin").request(method, "/api/ifood/auth")

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True and data["connected"] is True
    assert data["merchants"] == [{"id": MERCHANT_ID, "name": "Loja Teste", "corporateName": "Loja Teste LTDA"}]
    assert data["selectedMerchantId"] == MERCHANT_ID
    assert data["expiresIn"] == 3600 and data["expiresAt"]
    for forbidden in ("tokenSource", "authMode", "accessToken", "access_token", "token"):
        assert forbidden not in data
    for secret in (FAKE_ACCESS_TOKEN, FAKE_CLIENT_SECRET):
        assert secret not in response.text
    assert calls  # usou o transporte simulado, nunca a rede


def test_admin_sync_preserva_formato_da_resposta(monkeypatch):
    _fake_ifood(monkeypatch)
    response = _http("admin").post("/api/ifood/sync", json={"merchantId": MERCHANT_ID})

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["merchant"]["id"] == MERCHANT_ID
    assert (data["totalItems"], data["activeItems"], data["pausedItems"], data["categories"]) == (2, 1, 1, 1)
    assert data["timestamp"] and "Suco" in data["csv"]
    assert FAKE_ACCESS_TOKEN not in response.text


def test_admin_sync_continua_validando_merchant_id(monkeypatch):
    _fake_ifood(monkeypatch)
    assert _http("admin").post("/api/ifood/sync", json={"merchantId": "nao-e-uuid"}).status_code == 400
    other = "11111111-2222-4333-8444-555555555555"
    assert _http("admin").post("/api/ifood/sync", json={"merchantId": other}).status_code == 403


def test_erro_do_ifood_para_admin_nao_vaza_credenciais(monkeypatch):
    _fake_ifood(monkeypatch, token_status=401)
    response = _http("admin").get("/api/ifood/auth")

    assert response.status_code == 401
    body = json.dumps(response.json())
    assert FAKE_CLIENT_SECRET not in body and FAKE_CLIENT_ID not in body


def test_sanitize_remove_token_manual_e_token_em_cache():
    client = IFoodClient(FAKE_CLIENT_ID, FAKE_CLIENT_SECRET)
    client.manual_token = "token-manual-ficticio"
    client._token = Token(FAKE_ACCESS_TOKEN, 3600, 0.0)

    safe = client._sanitize(f"falha com {client.manual_token} e {FAKE_ACCESS_TOKEN} e {FAKE_CLIENT_SECRET}")

    for secret in (client.manual_token, FAKE_ACCESS_TOKEN, FAKE_CLIENT_SECRET):
        assert secret not in safe
