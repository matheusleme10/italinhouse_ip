"""O Preview NUNCA usa o Blob de produção (nem o inverso) — inclusive no estado de segurança do login individual.

O SDK do Vercel Blob é simulado: cada cliente aberto registra o token com que foi criado, e o teste verifica que
apenas o token do estágio chegou ao SDK (async do portal e sync do login individual).
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend import hosting, storage
from backend import main as main_module
from backend.auth_v2 import runtime as auth_runtime
from backend.auth_v2.state import BlobBackend, LocalFileBackend, StateUnavailable, UnavailableBackend

PREVIEW_TOKEN = "vercel_blob_rw_PrevStore123_aaaaaaaaaaaaaaaa"
PROD_TOKEN = "vercel_blob_rw_ProdStore456_bbbbbbbbbbbbbbbb"
OTHER_PROD_TOKEN = "vercel_blob_rw_OtherProd789_cccccccccccccccc"

STAGE_VARS = ("VERCEL", "VERCEL_ENV", "APP_ENV", "AWS_LAMBDA_FUNCTION_NAME", "APP_EPHEMERAL_FS",
              storage.PREVIEW_STORE_ID_VAR, "STORAGE_BACKEND")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(monkeypatch):
    """Ambiente limpo; `set_env(**vars)` define as variáveis do cenário."""
    import os

    for key in [k for k in os.environ if k.endswith("_READ_WRITE_TOKEN")] + list(STAGE_VARS):
        monkeypatch.setenv(key, "")        # registra o estado original para restaurar no fim (o script também define APP_ENV)
        monkeypatch.delenv(key)

    def set_env(**values):
        for key, value in values.items():
            monkeypatch.setenv(key, value)

    return set_env


# --------------------------------------------------------------------------------------- estágio
def test_vercel_env_is_authoritative_and_app_env_is_the_fallback(env):
    assert hosting.deployment_stage() == ""
    env(APP_ENV="preview")
    assert hosting.deployment_stage() == "preview"
    env(VERCEL_ENV="production")                      # APP_ENV não pode sobrescrever a plataforma
    assert hosting.deployment_stage() == "production"
    env(VERCEL_ENV="preview", APP_ENV="production")   # `APP_ENV=production` esquecido em "All Environments"
    assert hosting.deployment_stage() == "preview"


def test_unknown_stage_values_are_treated_as_unknown(env):
    env(APP_ENV="qualquer-coisa")
    assert hosting.deployment_stage() == ""


# --------------------------------------------------------------------------------------- resolução do token
def test_preview_uses_only_the_preview_token_and_never_falls_back(env):
    env(VERCEL_ENV="preview", BLOB_READ_WRITE_TOKEN=PROD_TOKEN, STORAGE_READ_WRITE_TOKEN=OTHER_PROD_TOKEN)
    assert storage.resolve_blob_token() == ("", "preview-token-missing")      # tokens de produção presentes: ignorados
    env(BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    assert storage.resolve_blob_token() == (PREVIEW_TOKEN, "BLOB_PREVIEW_READ_WRITE_TOKEN")


def test_preview_checks_token_against_declared_store_id(env):
    env(VERCEL_ENV="preview", BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    for declared in ("PrevStore123", "store_PrevStore123", "STORE_PREVSTORE123"):     # prefixo/caixa não importam
        env(BLOB_PREVIEW_STORE_ID=declared)
        assert storage.resolve_blob_token() == (PREVIEW_TOKEN, "BLOB_PREVIEW_READ_WRITE_TOKEN")
    env(BLOB_PREVIEW_STORE_ID="store_ProdStore456")                                    # id de OUTRO store
    assert storage.resolve_blob_token() == ("", "preview-store-mismatch")


def test_preview_refuses_a_token_that_points_to_the_same_store_as_a_production_token(env):
    env(VERCEL_ENV="preview", BLOB_PREVIEW_READ_WRITE_TOKEN=PROD_TOKEN, BLOB_READ_WRITE_TOKEN=PROD_TOKEN)
    assert storage.resolve_blob_token() == ("", "preview-uses-production-store")      # mesmo valor
    env(BLOB_PREVIEW_READ_WRITE_TOKEN="vercel_blob_rw_ProdStore456_outrosegredo")
    assert storage.resolve_blob_token() == ("", "preview-uses-production-store")      # mesmo store, outro segredo


def test_production_behaviour_is_unchanged_and_never_uses_the_preview_token(env):
    env(VERCEL_ENV="production", BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    assert storage.resolve_blob_token() == ("", "missing")                             # só o do Preview: ignorado
    env(STORAGE_READ_WRITE_TOKEN=OTHER_PROD_TOKEN)                                     # prefixo da integração (legado)
    assert storage.resolve_blob_token() == (OTHER_PROD_TOKEN, "integration-prefixed")
    env(BLOB_READ_WRITE_TOKEN=PROD_TOKEN)                                              # nome padrão tem prioridade
    assert storage.resolve_blob_token() == (PROD_TOKEN, "BLOB_READ_WRITE_TOKEN")


def test_local_and_unknown_stage_keep_the_legacy_resolution(env):
    assert storage.resolve_blob_token() == ("", "missing")
    env(BLOB_READ_WRITE_TOKEN=PROD_TOKEN, BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    assert storage.resolve_blob_token() == (PROD_TOKEN, "BLOB_READ_WRITE_TOKEN")
    env(APP_ENV="preview")                                                            # testar o Preview a partir da máquina local
    assert storage.resolve_blob_token() == (PREVIEW_TOKEN, "BLOB_PREVIEW_READ_WRITE_TOKEN")


# --------------------------------------------------------------------------------------- SDK simulado
class _FakeSDK:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.tokens: list[tuple[str, object]] = []         # ("async"|"sync", token usado ao abrir o cliente)

    def install(self, monkeypatch):
        sdk = self

        class _NotFound(Exception):
            pass

        class AsyncBlobClient:
            def __init__(self, token=None):
                sdk.tokens.append(("async", token))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, path, **kw):
                if path not in sdk.objects:
                    raise _NotFound(path)
                return types.SimpleNamespace(status_code=200, content=sdk.objects[path], stream=None)

            async def put(self, path, body, **kw):
                sdk.objects[path] = bytes(body)

            async def delete(self, paths, **kw):
                for p in ([paths] if isinstance(paths, str) else paths):
                    sdk.objects.pop(p, None)

            async def list_objects(self, *, prefix=None, limit=None, **kw):
                names = sorted(p for p in sdk.objects if p.startswith(prefix or ""))[: limit or 1000]
                return types.SimpleNamespace(blobs=[types.SimpleNamespace(pathname=n) for n in names])

        class BlobClient:
            def __init__(self, token=None):
                sdk.tokens.append(("sync", token))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, path, **kw):
                if path not in sdk.objects:
                    raise _NotFound(path)
                return types.SimpleNamespace(status_code=200, content=sdk.objects[path])

            def put(self, path, body, **kw):
                sdk.objects[path] = bytes(body)

        module = types.ModuleType("vercel.blob")
        module.AsyncBlobClient, module.BlobClient, module.BlobNotFoundError = AsyncBlobClient, BlobClient, _NotFound
        package = types.ModuleType("vercel")
        package.blob = module
        monkeypatch.setitem(sys.modules, "vercel", package)
        monkeypatch.setitem(sys.modules, "vercel.blob", module)
        return sdk


@pytest.fixture
def sdk(monkeypatch):
    return _FakeSDK().install(monkeypatch)


@pytest.fixture
def portal_state(monkeypatch):
    for name in ("_CURRENT_PAYLOAD_CACHE", "_SUMMARY_CACHE"):
        monkeypatch.setattr(main_module, name, None)
    main_module._CATALOG_CHUNK_CACHE.clear()


# --------------------------------------------------------------------------------------- ponta a ponta
def test_preview_reads_and_writes_only_through_the_preview_token_async_and_sync(env, sdk, monkeypatch, portal_state):
    env(VERCEL="1", VERCEL_ENV="preview", BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN,
        BLOB_PREVIEW_STORE_ID="store_PrevStore123", BLOB_READ_WRITE_TOKEN=PROD_TOKEN, STORAGE_READ_WRITE_TOKEN=OTHER_PROD_TOKEN)
    token, source = storage.resolve_blob_token()
    monkeypatch.setattr(main_module, "BLOB_TOKEN", token)
    monkeypatch.setattr(main_module, "BLOB_TOKEN_SOURCE", source)

    # caminho assíncrono do portal (dados, preços, configurações, log de acesso)
    run(main_module.write_current_payload({"rows": [{"a": 1}], "uploadedAt": "t"}))
    run(main_module.write_price_overrides({"a||b": 2}))
    assert run(main_module.read_price_overrides()) == {"a||b": 2}
    run(main_module._save_access_event({"id": "e1", "accessedAt": "2026-01-01T00:00:00Z"}))
    assert [e["id"] for e in run(main_module._read_access_events(10))] == ["e1"]
    assert run(main_module.delete_access_events()) == 1

    # caminho síncrono do login individual (bloqueios, revogação, auditoria)
    backend = auth_runtime._state_backend(None)
    assert isinstance(backend, BlobBackend)
    backend.write("ital-dashboard/auth-v2/teste", {"falhas": 1})
    assert backend.read("ital-dashboard/auth-v2/teste") == {"falhas": 1}

    kinds = {kind for kind, _ in sdk.tokens}
    assert kinds == {"async", "sync"}                                              # os dois caminhos foram exercitados
    assert {tok for _, tok in sdk.tokens} == {PREVIEW_TOKEN}                       # e só o token do Preview chegou ao SDK


def test_preview_without_its_token_fails_closed_everywhere(env, sdk, monkeypatch, portal_state):
    env(VERCEL="1", VERCEL_ENV="preview", BLOB_READ_WRITE_TOKEN=PROD_TOKEN, STORAGE_READ_WRITE_TOKEN=OTHER_PROD_TOKEN)
    token, source = storage.resolve_blob_token()
    assert (token, source) == ("", "preview-token-missing")
    monkeypatch.setattr(main_module, "BLOB_TOKEN", token)

    # portal: sem armazenamento (nunca outro store, nunca disco local)
    assert run(main_module.read_current_payload()) is None
    with pytest.raises(main_module.CloudStorageError):
        run(main_module.write_current_payload({"rows": []}))

    # login individual: o estado de segurança fica indisponível e o chamador NEGA
    backend = auth_runtime._state_backend(None)
    assert isinstance(backend, UnavailableBackend) and not isinstance(backend, LocalFileBackend)
    with pytest.raises(StateUnavailable):
        backend.read("x")
    with pytest.raises(StateUnavailable):
        backend.write("x", {})

    assert sdk.tokens == [] and sdk.objects == {}                                  # o SDK nem chegou a ser aberto


def test_production_keeps_using_its_token_and_the_preview_variables_are_ignored(env, sdk, monkeypatch, portal_state):
    env(VERCEL="1", VERCEL_ENV="production", BLOB_READ_WRITE_TOKEN=PROD_TOKEN, BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    token, source = storage.resolve_blob_token()
    assert (token, source) == (PROD_TOKEN, "BLOB_READ_WRITE_TOKEN")
    monkeypatch.setattr(main_module, "BLOB_TOKEN", token)
    run(main_module.write_price_overrides({"x||y": 1}))
    backend = auth_runtime._state_backend(None)
    backend.write("ital-dashboard/auth-v2/p", {"ok": 1})
    assert {tok for _, tok in sdk.tokens} == {PROD_TOKEN}


def test_local_development_without_token_still_uses_local_files(env, tmp_path):
    backend = auth_runtime._state_backend(None)                                    # sem token e sem ambiente efêmero
    assert isinstance(backend, LocalFileBackend)


# --------------------------------------------------------------------------------------- sem fallback do SDK ao ambiente
def test_adapters_never_open_a_client_without_an_explicit_token(env, sdk):
    """Sem token explícito o SDK procuraria `BLOB_READ_WRITE_TOKEN` no ambiente (poderia ser o de produção)."""
    env(BLOB_READ_WRITE_TOKEN=PROD_TOKEN)
    for bad in ("", "   ", None):
        with pytest.raises(storage.StorageConfigError):
            storage.VercelBlobStorage(bad)                                          # type: ignore[arg-type]
        with pytest.raises(storage.StorageConfigError):
            storage.create_storage(bad)                                             # type: ignore[arg-type]
    blank = BlobBackend("")
    with pytest.raises(StateUnavailable):
        blank.read("x")
    with pytest.raises(StateUnavailable):
        blank.write("x", {})
    assert sdk.tokens == []


# --------------------------------------------------------------------------------------- /api/health
def test_health_exposes_stage_and_token_origin_but_never_the_token(env, monkeypatch):
    env(VERCEL="1", VERCEL_ENV="preview", BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    token, source = storage.resolve_blob_token()
    monkeypatch.setattr(main_module, "BLOB_TOKEN", token)
    monkeypatch.setattr(main_module, "BLOB_TOKEN_SOURCE", source)
    body = run(main_module.health())
    assert body["deploymentStage"] == "preview"
    assert body["blobTokenSource"] == "BLOB_PREVIEW_READ_WRITE_TOKEN"
    assert body["blobConfigured"] is True and body["storageMode"] == "vercel-blob"
    assert PREVIEW_TOKEN not in str(body) and "PrevStore123" not in str(body)

    monkeypatch.setattr(main_module, "BLOB_TOKEN", "")
    monkeypatch.setattr(main_module, "BLOB_TOKEN_SOURCE", "preview-token-missing")
    body = run(main_module.health())
    assert body["blobConfigured"] is False and body["storageMode"] == "unavailable"
    assert body["blobTokenSource"] == "preview-token-missing"


# --------------------------------------------------------------------------------------- script de validação
def _script():
    import scripts.validar_blob_preview as module

    return module


def test_validation_script_roundtrip_passes_and_never_prints_the_token(env, sdk, monkeypatch, capsys):
    module = _script()
    env(BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN, BLOB_PREVIEW_STORE_ID="store_PrevStore123",
        BLOB_READ_WRITE_TOKEN=PROD_TOKEN)                                           # o de produção é ignorado
    monkeypatch.setattr(module, "anonymous_status", lambda url: 403)
    assert module.main([]) == 0
    out = capsys.readouterr().out
    assert "FALHOU" not in out and "[OK] objeto NÃO é legível sem credencial" in out
    assert "gravação privada" in out and "leitura privada" in out and "caminho síncrono" in out
    assert PREVIEW_TOKEN not in out and PROD_TOKEN not in out
    assert sdk.objects == {}                                                        # objetos de teste removidos
    assert {tok for _, tok in sdk.tokens} == {PREVIEW_TOKEN}


def test_validation_script_flags_a_public_store_and_keeps_objects_with_keep(env, sdk, monkeypatch, capsys):
    module = _script()
    env(BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    monkeypatch.setattr(module, "anonymous_status", lambda url: 200)                # legível sem credencial = público
    assert module.main(["--keep"]) == 1
    out = capsys.readouterr().out
    assert "[FALHOU] objeto NÃO é legível sem credencial" in out
    assert len(sdk.objects) == 2                                                    # --keep conserva os objetos de teste


def test_validation_script_aborts_without_the_preview_token_even_with_production_token(env, sdk, capsys):
    module = _script()
    env(BLOB_READ_WRITE_TOKEN=PROD_TOKEN)
    assert module.main([]) == 2
    out = capsys.readouterr().out
    assert "preview-token-missing" in out and PROD_TOKEN not in out
    assert sdk.tokens == []


def test_validation_script_refuses_to_run_in_a_production_environment(env, sdk, capsys):
    module = _script()
    env(VERCEL_ENV="production", BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    assert module.main([]) == 2
    assert sdk.tokens == []


def test_validation_script_reports_provider_failures_without_leaking(env, sdk, monkeypatch, capsys):
    module = _script()
    env(BLOB_PREVIEW_READ_WRITE_TOKEN=PREVIEW_TOKEN)
    import vercel.blob as sdk_module

    async def broken_put(self, path, body, **kw):
        raise RuntimeError(f"negado para {PREVIEW_TOKEN}")

    monkeypatch.setattr(sdk_module.AsyncBlobClient, "put", broken_put)
    monkeypatch.setattr(module, "anonymous_status", lambda url: 403)
    assert module.main([]) == 1
    out = capsys.readouterr().out
    assert "[FALHOU] gravação privada" in out and PREVIEW_TOKEN not in out
