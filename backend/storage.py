"""Camada de armazenamento de objetos — portável entre provedores de hospedagem.

É o único módulo ASSÍNCRONO do backend que conhece o provedor de objetos (hoje, o Vercel Blob).
`backend/main.py` fala apenas com o contrato `ObjectStorage`; regras de negócio, autenticação, integração
iFood e acesso ao PostgreSQL não importam nenhum SDK de hospedagem.

(O login individual tem o seu próprio adaptador SÍNCRONO, `auth_v2/state.py::BlobBackend`, atrás da porta
`StateBackend`; os dois são os únicos pontos que importam `vercel.blob`. Ver docs/PORTABILIDADE_AWS.md.)

Contrato (vale para qualquer provedor):
  * os objetos são sempre PRIVADOS (nunca públicos);
  * `get` devolve `None` quando o objeto não existe (ou a resposta não é um "200"); qualquer outra falha
    (rede, credencial, cota…) PROPAGA como exceção do provedor — cada chamador decide se engole ou converte;
  * `put` sobrescreve; `delete` aceita um caminho ou vários e não falha por inexistência no Vercel Blob;
  * os caminhos são strings com "/" (ex.: "ital-dashboard/summary.json.gz") — viram chaves no S3, sem mudança.

Como migrar (ex.: Amazon S3): implemente `ObjectStorage` numa nova classe (boto3/aioboto3), registre-a em
`_PROVIDERS` e selecione-a com `STORAGE_BACKEND=s3`. Credenciais vêm do ambiente/papel IAM, não do código.
"""
from __future__ import annotations

import asyncio
import os
from typing import Callable, Protocol, Sequence

DEFAULT_PROVIDER = "vercel_blob"
DEFAULT_CONCURRENCY = 12


class StorageConfigError(RuntimeError):
    """Provedor de armazenamento inexistente ou mal configurado (erro de configuração, não de execução)."""


class ObjectStorage(Protocol):
    async def get(self, path: str) -> bytes | None: ...

    async def get_many(self, paths: Sequence[str], *, concurrency: int = DEFAULT_CONCURRENCY) -> list[bytes | None]: ...

    async def put(self, path: str, data: bytes, *, content_type: str, cache_max_age: int = 0) -> None: ...

    async def delete(self, paths: str | Sequence[str]) -> None: ...

    async def list_paths(self, prefix: str, *, limit: int) -> list[str]: ...


# ---------------------------------------------------------------------------------------------- ambiente
def resolve_blob_token() -> tuple[str, str]:
    """Token do Vercel Blob e de onde veio. Aceita o nome padrão `BLOB_READ_WRITE_TOKEN` ou, se a integração
    tiver criado a variável com prefixo próprio (ex.: `X_READ_WRITE_TOKEN`), a primeira que existir.
    ATENÇÃO (Preview): se a variável de produção estiver em "All Environments", o Preview usaria o Blob de produção."""
    direct = os.getenv("BLOB_READ_WRITE_TOKEN", "").strip()
    if direct:
        return direct, "BLOB_READ_WRITE_TOKEN"
    for key, value in os.environ.items():
        if key.endswith("_READ_WRITE_TOKEN") and value.strip():
            return value.strip(), "integration-prefixed"
    return "", "missing"


def provider_name() -> str:
    return os.getenv("STORAGE_BACKEND", "").strip().lower() or DEFAULT_PROVIDER


# ---------------------------------------------------------------------------------------------- Vercel Blob
async def _blob_result_bytes(result) -> bytes | None:
    """Extrai o corpo nas versões atuais e anteriores do SDK do Vercel Blob (`content` ou `stream`)."""
    if result is None or getattr(result, "status_code", 0) != 200:
        return None
    content = getattr(result, "content", None)
    if isinstance(content, bytes):
        return content
    stream = getattr(result, "stream", None)
    if stream is None:
        return None
    return b"".join([chunk async for chunk in stream])


class VercelBlobStorage:
    """Adaptador do Vercel Blob (SDK `vercel`, importado só quando usado). Acesso sempre privado."""

    def __init__(self, token: str):
        self._token = token

    def _client(self):
        from vercel.blob import AsyncBlobClient

        return AsyncBlobClient(token=self._token)

    async def get(self, path: str) -> bytes | None:
        from vercel.blob import BlobNotFoundError

        try:
            async with self._client() as client:
                return await _blob_result_bytes(await client.get(path, access="private"))
        except BlobNotFoundError:
            return None

    async def get_many(self, paths: Sequence[str], *, concurrency: int = DEFAULT_CONCURRENCY) -> list[bytes | None]:
        from vercel.blob import BlobNotFoundError

        async with self._client() as client:
            semaphore = asyncio.Semaphore(concurrency)

            async def read_one(path: str) -> bytes | None:
                async with semaphore:
                    try:
                        return await _blob_result_bytes(await client.get(path, access="private"))
                    except BlobNotFoundError:
                        return None

            return list(await asyncio.gather(*(read_one(path) for path in paths)))

    async def put(self, path: str, data: bytes, *, content_type: str, cache_max_age: int = 0) -> None:
        async with self._client() as client:
            await client.put(
                path,
                data,
                access="private",
                content_type=content_type,
                overwrite=True,
                cache_control_max_age=cache_max_age,
            )

    async def delete(self, paths: str | Sequence[str]) -> None:
        async with self._client() as client:
            await client.delete(paths if isinstance(paths, str) else list(paths))

    async def list_paths(self, prefix: str, *, limit: int) -> list[str]:
        async with self._client() as client:
            listing = await client.list_objects(prefix=prefix, limit=limit)
            return [item.pathname for item in listing.blobs]


# ---------------------------------------------------------------------------------------------- seleção
_PROVIDERS: dict[str, Callable[[str], ObjectStorage]] = {
    "vercel_blob": VercelBlobStorage,
    # "s3": S3Storage,   # migração AWS: implementar ObjectStorage com boto3/aioboto3 e registrar aqui
}


def create_storage(token: str) -> ObjectStorage:
    """Instancia o provedor escolhido por `STORAGE_BACKEND` (padrão: Vercel Blob). `token` é a credencial do
    provedor atual; um provedor futuro pode ignorá-la e ler a própria configuração do ambiente."""
    name = provider_name()
    factory = _PROVIDERS.get(name)
    if factory is None:
        raise StorageConfigError(
            f"STORAGE_BACKEND='{name}' não é suportado. Disponíveis: {', '.join(sorted(_PROVIDERS))}."
        )
    return factory(token)
