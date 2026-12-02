"""Camada de armazenamento (backend/storage.py): contrato, seleção de provedor e regra de portabilidade.

Nada aqui acessa o Vercel Blob de verdade: o SDK é substituído por um simulado em memória.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import types
from pathlib import Path

import pytest

from backend import hosting
from backend import main as main_module
from backend import storage

BACKEND = Path(__file__).resolve().parents[1] / "backend"


# ------------------------------------------------------------------------------ SDK simulado
class _NotFound(Exception):
    pass


class _FakeSDK:
    """Registra cada chamada; guarda objetos em memória."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple] = []
        self.status: dict[str, int] = {}
        self.stream_paths: set[str] = set()
        self.fail: dict[str, Exception] = {}

    def install(self, monkeypatch):
        sdk = self

        class _Result:
            def __init__(self, path):
                self.status_code = sdk.status.get(path, 200)
                data = sdk.objects[path]
                if path in sdk.stream_paths:
                    async def gen():
                        for i in range(0, len(data), 5):
                            yield data[i:i + 5]
                    self.stream, self.content = gen(), None
                else:
                    self.content, self.stream = data, None

        class AsyncBlobClient:
            def __init__(self, token=None):
                sdk.calls.append(("client", token))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, path, **kw):
                sdk.calls.append(("get", path, kw))
                if path in sdk.fail:
                    raise sdk.fail[path]
                if path not in sdk.objects:
                    raise _NotFound(path)
                return _Result(path)

            async def put(self, path, body, **kw):
                sdk.calls.append(("put", path, kw))
                sdk.objects[path] = bytes(body)

            async def delete(self, paths, **kw):
                sdk.calls.append(("delete", paths))
                for p in ([paths] if isinstance(paths, str) else paths):
                    sdk.objects.pop(p, None)

            async def list_objects(self, *, prefix=None, limit=None, **kw):
                sdk.calls.append(("list", prefix, limit))
                names = sorted(p for p in sdk.objects if p.startswith(prefix or ""))[: limit or 1000]
                return types.SimpleNamespace(blobs=[types.SimpleNamespace(pathname=n) for n in names])

        module = types.ModuleType("vercel.blob")
        module.AsyncBlobClient, module.BlobNotFoundError = AsyncBlobClient, _NotFound
        package = types.ModuleType("vercel")
        package.blob = module
        monkeypatch.setitem(sys.modules, "vercel", package)
        monkeypatch.setitem(sys.modules, "vercel.blob", module)
        return sdk


@pytest.fixture
def sdk(monkeypatch):
    return _FakeSDK().install(monkeypatch)


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------------------ adaptador Vercel Blob
def test_vercel_adapter_get_returns_none_when_missing_or_not_200(sdk):
    store = storage.VercelBlobStorage("tok")
    assert run(store.get("a/b.json")) is None                       # inexistente (BlobNotFoundError)
    sdk.objects["a/b.json"] = b"{}"
    sdk.status["a/b.json"] = 404
    assert run(store.get("a/b.json")) is None                       # resposta que não é 200
    sdk.status.clear()
    assert run(store.get("a/b.json")) == b"{}"


def test_vercel_adapter_get_reads_stream_bodies_and_always_private(sdk):
    sdk.objects["x"] = b"conteudo-em-varios-pedacos"
    sdk.stream_paths.add("x")
    assert run(storage.VercelBlobStorage("tok").get("x")) == b"conteudo-em-varios-pedacos"
    assert ("get", "x", {"access": "private"}) in sdk.calls


def test_vercel_adapter_get_propagates_other_failures(sdk):
    sdk.objects["x"] = b"1"
    sdk.fail["x"] = RuntimeError("rede")
    with pytest.raises(RuntimeError, match="rede"):
        run(storage.VercelBlobStorage("tok").get("x"))


def test_vercel_adapter_put_is_private_and_overwrites(sdk):
    run(storage.VercelBlobStorage("tok").put("p.gz", b"zz", content_type="application/gzip", cache_max_age=60))
    assert sdk.objects["p.gz"] == b"zz"
    assert ("put", "p.gz", {"access": "private", "content_type": "application/gzip", "overwrite": True,
                            "cache_control_max_age": 60}) in sdk.calls
    assert ("client", "tok") in sdk.calls                            # o token configurado chega ao SDK


def test_vercel_adapter_get_many_keeps_order_and_marks_missing(sdk):
    sdk.objects.update({"1": b"um", "3": b"tres"})
    got = run(storage.VercelBlobStorage("tok").get_many(["1", "2", "3"], concurrency=2))
    assert got == [b"um", None, b"tres"]


def test_vercel_adapter_list_and_delete(sdk):
    sdk.objects.update({"logs/1": b"a", "logs/2": b"b", "outro/3": b"c"})
    store = storage.VercelBlobStorage("tok")
    assert run(store.list_paths("logs/", limit=10)) == ["logs/1", "logs/2"]
    run(store.delete(["logs/1", "logs/2"]))
    run(store.delete("outro/3"))
    assert sdk.objects == {}


# ------------------------------------------------------------------------------ configuração / seleção
def test_provider_defaults_to_vercel_blob_and_rejects_unknown(monkeypatch):
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    assert storage.provider_name() == "vercel_blob"
    assert isinstance(storage.create_storage("tok"), storage.VercelBlobStorage)
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    with pytest.raises(storage.StorageConfigError, match="s3"):
        storage.create_storage("tok")


def test_resolve_blob_token_prefers_standard_name(monkeypatch):
    for key in [k for k in list(__import__("os").environ) if k.endswith("_READ_WRITE_TOKEN")]:
        monkeypatch.delenv(key, raising=False)
    assert storage.resolve_blob_token() == ("", "missing")
    monkeypatch.setenv("ABC_READ_WRITE_TOKEN", "prefixado")
    assert storage.resolve_blob_token() == ("prefixado", "integration-prefixed")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "padrao")
    assert storage.resolve_blob_token() == ("padrao", "BLOB_READ_WRITE_TOKEN")


def test_ephemeral_runtime_detection(monkeypatch):
    for name in ("VERCEL", "AWS_LAMBDA_FUNCTION_NAME", "APP_EPHEMERAL_FS"):
        monkeypatch.delenv(name, raising=False)
    assert hosting.is_ephemeral_runtime() is False
    for name in ("VERCEL", "AWS_LAMBDA_FUNCTION_NAME", "APP_EPHEMERAL_FS"):
        monkeypatch.setenv(name, "1")
        assert hosting.is_ephemeral_runtime() is True
        monkeypatch.delenv(name)


def test_secure_cookies_do_not_depend_on_the_hosting_platform(monkeypatch):
    """Na AWS a variável VERCEL não existe: NODE_ENV=production ou APP_COOKIE_SECURE=1 mantêm o `Secure`."""
    for name in ("VERCEL", "NODE_ENV", "APP_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    assert hosting.secure_cookies() is False                        # desenvolvimento local (http)
    monkeypatch.setenv("NODE_ENV", "production")
    assert hosting.secure_cookies() is True
    monkeypatch.delenv("NODE_ENV")
    monkeypatch.setenv("APP_COOKIE_SECURE", "1")
    assert hosting.secure_cookies() is True
    monkeypatch.delenv("APP_COOKIE_SECURE")
    monkeypatch.setenv("VERCEL", "1")                               # comportamento atual preservado
    assert hosting.secure_cookies() is True


# ------------------------------------------------------------------------------ main.py só fala com o contrato
class _MemoryStore:
    """Provedor fictício (nenhum SDK): prova que main.py depende só de `ObjectStorage`."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.puts: list[tuple[str, str, int]] = []

    async def get(self, path):
        return self.objects.get(path)

    async def get_many(self, paths, *, concurrency=12):
        return [self.objects.get(p) for p in paths]

    async def put(self, path, data, *, content_type, cache_max_age=0):
        self.objects[path] = data
        self.puts.append((path, content_type, cache_max_age))

    async def delete(self, paths):
        for p in ([paths] if isinstance(paths, str) else paths):
            self.objects.pop(p, None)

    async def list_paths(self, prefix, *, limit):
        return sorted(p for p in self.objects if p.startswith(prefix))[:limit]


@pytest.fixture
def memory_store(monkeypatch):
    store = _MemoryStore()
    monkeypatch.setattr(main_module, "BLOB_TOKEN", "qualquer-credencial")
    monkeypatch.setattr(main_module, "_object_store", lambda: store)
    monkeypatch.setattr(main_module, "_CURRENT_PAYLOAD_CACHE", None)
    monkeypatch.setattr(main_module, "_SUMMARY_CACHE", None)
    main_module._CATALOG_CHUNK_CACHE.clear()
    monkeypatch.delitem(sys.modules, "vercel", raising=False)      # main não pode precisar do SDK
    monkeypatch.delitem(sys.modules, "vercel.blob", raising=False)
    return store


def test_main_uses_only_the_storage_contract(memory_store):
    payload = {"rows": [{"a": 1}], "uploadedAt": "t"}
    run(main_module.write_current_payload(payload))
    assert memory_store.puts[-1] == (main_module.BLOB_PATH, "application/gzip", 60)
    main_module._CURRENT_PAYLOAD_CACHE = None
    assert run(main_module.read_current_payload()) == payload

    run(main_module.write_summary_payload({"manifest": {}}))
    run(main_module.write_catalog_chunk("2026-01", {"rows": [1]}))
    assert memory_store.puts[-1] == (f"{main_module.CATALOG_CHUNK_BLOB_PREFIX}2026-01.json.gz", "application/gzip", 300)
    main_module._CATALOG_CHUNK_CACHE.clear()
    assert run(main_module.read_catalog_chunk("2026-01")) == {"rows": [1]}
    run(main_module.delete_catalog_chunk("2026-01"))
    assert run(main_module.read_catalog_chunk("2026-01")) is None

    run(main_module.write_price_overrides({"a||b": 2}))
    assert run(main_module.read_price_overrides()) == {"a||b": 2}
    assert memory_store.puts[-1][1:] == ("application/json", 0)


def test_main_defaults_when_objects_do_not_exist(memory_store):
    assert run(main_module.read_current_payload()) is None
    assert run(main_module.read_summary_payload()) is None
    assert run(main_module.read_price_overrides()) == {}
    assert run(main_module.read_alert_ignores()) == {}
    assert run(main_module.read_feedback_settings()) == {"sheetCsvUrl": ""}
    assert run(main_module.read_access_settings()) == {"allowedDomains": ["italinhouse.com"]}


def test_access_log_roundtrip_and_purge_through_the_contract(memory_store):
    for i in range(3):
        run(main_module._save_access_event({"id": f"e{i}", "accessedAt": f"2026-01-0{i + 1}T00:00:00Z"}))
    memory_store.objects[f"{main_module.ACCESS_LOG_PREFIX}lixo.json"] = b"\xff nao e json"
    events = run(main_module._read_access_events(10))
    assert [e["id"] for e in events] == ["e2", "e1", "e0"]            # mais recente primeiro; lixo ignorado
    assert run(main_module.delete_access_events()) == 4
    assert memory_store.objects == {}


def test_storage_misconfiguration_is_reported_as_cloud_storage_error(memory_store, monkeypatch):
    monkeypatch.setattr(main_module, "_object_store", lambda: (_ for _ in ()).throw(storage.StorageConfigError("x")))
    with pytest.raises(main_module.CloudStorageError):
        run(main_module.write_current_payload({"rows": []}))


# ------------------------------------------------------------------------------ regra de portabilidade
ALLOWED_VERCEL_SDK = {"storage.py", "auth_v2/state.py"}


def _py_sources():
    for path in sorted(BACKEND.rglob("*.py")):
        yield path.relative_to(BACKEND).as_posix(), path.read_text(encoding="utf-8")


def test_only_the_adapters_import_the_vercel_sdk():
    """Regra de arquitetura: o SDK da Vercel só pode ser importado pelos dois adaptadores documentados."""
    offenders = [
        name for name, text in _py_sources()
        if name not in ALLOWED_VERCEL_SDK and re.search(r"^\s*(from|import)\s+vercel\b", text, re.MULTILINE)
    ]
    assert offenders == [], f"SDK da Vercel fora dos adaptadores: {offenders}"


def test_platform_environment_variables_are_read_only_by_hosting_module():
    """Variáveis definidas pela plataforma (`VERCEL*`, `AWS_LAMBDA_*`) só podem ser lidas em backend/hosting.py;
    o restante do backend pergunta a ele e continua igual em qualquer hospedagem."""
    pattern = r"""(getenv\(|environ\.get\(|environ\[)\s*["'](VERCEL|AWS_LAMBDA)"""
    offenders = [name for name, text in _py_sources() if name != "hosting.py" and re.search(pattern, text)]
    assert offenders == [], offenders
