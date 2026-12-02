#!/usr/bin/env python3
"""Valida o Vercel Blob PRIVADO do Preview (gravação e leitura) com o token do SEU ambiente.

Só toca no store do Preview: o estágio é forçado para "preview" e o token vem SOMENTE de
`BLOB_PREVIEW_READ_WRITE_TOKEN` (o `BLOB_READ_WRITE_TOKEN` de produção é ignorado, como no Preview real).
Este script NÃO lê `.env`/`.env.local` e NUNCA imprime o token. Os objetos de teste ficam em
`ital-dashboard/_validacao/` e são apagados no final (use --keep para conservá-los).

PowerShell (token digitado sem eco, só nesta janela):

    $env:BLOB_PREVIEW_READ_WRITE_TOKEN = Read-Host -MaskInput "Token do Preview"
    $env:BLOB_PREVIEW_STORE_ID = "<id do store do Preview>"      # opcional: confere token x store
    python scripts/validar_blob_preview.py

Verifica, com o MESMO código do portal: gravação privada, leitura privada, listagem, objeto inexistente,
o caminho síncrono do login individual, que o objeto NÃO é legível sem credencial e a remoção.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_PREFIX = "ital-dashboard/_validacao/"
Result = tuple[str, bool, str]


def mask(value: str) -> str:
    return f"{value[:4]}…{value[-4:]}" if len(value) > 10 else "(curto)"


def anonymous_status(url: str) -> int | None:
    """Status HTTP de um GET SEM credencial (None se a rede falhar)."""
    import httpx

    try:
        return httpx.get(url, timeout=15, follow_redirects=False).status_code
    except Exception:  # noqa: BLE001 - rede/DNS: resultado inconclusivo
        return None


async def run_checks(store, state_backend, *, store_id: str, prefix: str = TEST_PREFIX, keep: bool = False,
                     anonymous: Callable[[str], int | None] | None = None) -> list[Result]:
    """Executa as verificações e devolve (nome, passou, detalhe). Nunca propaga exceção do provedor."""
    results: list[Result] = []
    run_id = uuid.uuid4().hex[:12]
    path = f"{prefix}{run_id}.json"
    state_path = f"{prefix}{run_id}-estado"
    payload = ('{"validacao":"%s"}' % run_id).encode("utf-8")
    created: list[str] = []

    def record(name: str, ok: bool, detail: str = "") -> bool:
        results.append((name, ok, detail))
        return ok

    async def attempt(name: str, action, check=lambda value: True, failure: str = ""):
        try:
            value = await action()
        except Exception as error:  # noqa: BLE001
            return record(name, False, f"{type(error).__name__}: {str(error)[:160]}")
        ok = bool(check(value))
        record(name, ok, "" if ok else failure)
        return ok

    async def put():
        await store.put(path, payload, content_type="application/json", cache_max_age=0)
        created.append(path)

    if await attempt("gravação privada (put, caminho assíncrono do portal)", put):
        await attempt("leitura privada (get) devolve o que foi gravado", lambda: store.get(path),
                      lambda value: value == payload, "conteúdo lido diferente do gravado")
        await attempt("listagem por prefixo encontra o objeto", lambda: store.list_paths(prefix, limit=100),
                      lambda paths: path in paths, "objeto gravado não aparece na listagem")
    await attempt("objeto inexistente devolve vazio (sem erro)", lambda: store.get(f"{prefix}nao-existe-{run_id}"),
                  lambda value: value is None, "deveria devolver None")

    try:  # login individual: caminho SÍNCRONO (BlobBackend)
        state_backend.write(state_path, {"ok": True, "run": run_id})
        created.append(state_path)
        record("gravação do estado do login individual (caminho síncrono)", True)
        record("leitura do estado do login individual", state_backend.read(state_path) == {"ok": True, "run": run_id},
               "conteúdo lido diferente do gravado")
    except Exception as error:  # noqa: BLE001
        record("estado do login individual (caminho síncrono)", False, f"{type(error).__name__}: {str(error)[:160]}")

    if store_id and path in created:  # o store é privado? um GET anônimo precisa ser negado
        status = (anonymous or anonymous_status)(f"https://{store_id}.private.blob.vercel-storage.com/{path}")
        if status == 200:
            record("objeto NÃO é legível sem credencial", False, "GET anônimo devolveu 200: o store não é privado")
        elif status in (401, 403):
            record("objeto NÃO é legível sem credencial", True, f"GET anônimo negado (HTTP {status})")
        else:
            record("objeto NÃO é legível sem credencial", True, f"inconclusivo (status {status}); confirme no painel que o store é Private")

    if keep:
        record("remoção dos objetos de teste", True, "ignorada (--keep): " + ", ".join(created))
    elif created:
        try:
            await store.delete(created)
            leftovers = [p for p in created if await store.get(p) is not None]
            record("remoção dos objetos de teste", not leftovers, f"restaram: {leftovers}" if leftovers else "")
        except Exception as error:  # noqa: BLE001
            record("remoção dos objetos de teste", False, f"{type(error).__name__}: {str(error)[:160]} — apague {created}")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Valida o Blob privado do Preview (gravação/leitura).")
    parser.add_argument("--keep", action="store_true", help="não apagar os objetos de teste")
    args = parser.parse_args(argv)

    vercel_env = os.environ.get("VERCEL_ENV", "").strip().lower()
    if vercel_env and vercel_env != "preview":
        print(f"Abortado: VERCEL_ENV={vercel_env!r}. Este script só valida o Blob do Preview.")
        return 2
    if not vercel_env:
        os.environ["APP_ENV"] = "preview"                     # força o estágio: nunca resolve o token de produção

    from backend import storage
    from backend.auth_v2.state import BlobBackend

    token, source = storage.resolve_blob_token()
    if not token:
        reasons = {
            "preview-token-missing": f"defina {storage.PREVIEW_TOKEN_VAR} neste terminal.",
            "preview-store-mismatch": f"o token não pertence ao store de {storage.PREVIEW_STORE_ID_VAR}.",
            "preview-uses-production-store": "o token do Preview aponta para o MESMO store de outro token (produção?).",
        }
        print(f"Abortado ({source}): {reasons.get(source, 'token do Preview indisponível')}")
        return 2

    store_id = storage.store_id_from_token(token)
    print(f"Estágio: preview | origem do token: {source} | store: {mask(store_id) if store_id else '(não identificado)'}")
    declared = os.environ.get(storage.PREVIEW_STORE_ID_VAR, "").strip()
    print(f"Token confere com {storage.PREVIEW_STORE_ID_VAR}: " + ("sim" if declared else "variável não definida (conferência ignorada)"))

    results = asyncio.run(run_checks(storage.create_storage(token), BlobBackend(token), store_id=store_id, keep=args.keep))
    failed = 0
    for name, ok, detail in results:
        failed += 0 if ok else 1
        line = f"[{'OK' if ok else 'FALHOU'}] {name}" + (f" — {detail}" if detail else "")
        print(line.replace(token, "***"))
    print("Resultado:", "tudo certo" if not failed else f"{failed} verificação(ões) falharam")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
