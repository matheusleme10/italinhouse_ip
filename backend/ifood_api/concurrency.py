"""Serialização de escritas concorrentes na MESMA entidade (item/adicional) dentro deste processo.

Por que existe: pausar/reativar lê o estado real do item, monta o PATCH mínimo, envia, confere por leitura posterior e relê o
catálogo. Se dois administradores (ou dois cliques/abas) agirem no mesmo item ao mesmo tempo, as duas operações leriam o mesmo
estado "antigo", enviariam PATCHs sobrepostos e a conferência de uma poderia ler o resultado da outra. Com a trava, a segunda
operação espera a primeira terminar e então relê o item: se ele já está no estado pedido, nada é enviado (`unchanged`).

Limite honesto: é uma trava POR PROCESSO. Em hospedagem serverless com várias instâncias ela não impede duas instâncias de
escreverem ao mesmo tempo; nesse caso o iFood continua sendo a fonte da verdade (a leitura posterior mostra o estado final).
Uma trava distribuída exigiria um armazenamento compartilhado e não faz parte desta etapa.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Hashable


class KeyedLocks:
    """Um `asyncio.Lock` por chave, descartado quando ninguém o usa (a memória não cresce com o tempo)."""

    def __init__(self) -> None:
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._users: dict[Hashable, int] = {}

    def busy(self, key: Hashable) -> bool:
        return key in self._locks and self._locks[key].locked()

    @asynccontextmanager
    async def hold(self, key: Hashable) -> AsyncIterator[bool]:
        """Espera a vez da chave. Entrega `True` se precisou esperar outra operação terminar (ficou na fila)."""
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._users[key] = self._users.get(key, 0) + 1
        waited = lock.locked()
        try:
            async with lock:
                yield waited
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                self._users.pop(key, None)
                self._locks.pop(key, None)

    def size(self) -> int:
        return len(self._locks)


ENTITY_LOCKS = KeyedLocks()


def entity_key(merchant_id: str, item_id: str | None, fallback: str = "") -> tuple[str, str]:
    """Chave da trava: a loja e o ITEM dono da escrita (adicional usa o item que o contém; sem item, o próprio id)."""
    return (str(merchant_id).lower(), str(item_id or fallback).lower())
