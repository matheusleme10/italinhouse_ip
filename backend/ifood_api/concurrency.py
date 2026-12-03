"""Serialização de escritas concorrentes na MESMA entidade (item/adicional) dentro deste processo.

Por que existe: pausar/reativar lê o estado real do item, monta o PATCH mínimo, envia, confere por leitura posterior e relê o
catálogo. Se dois administradores (ou dois cliques/abas) agirem no mesmo item ao mesmo tempo, as duas operações leriam o mesmo
estado "antigo", enviariam PATCHs sobrepostos e a conferência de uma poderia ler o resultado da outra. Com a trava, a segunda
operação espera a primeira terminar e então relê o item: se ele já está no estado pedido, nada é enviado (`unchanged`).

LIMITE (leia antes de confiar nesta trava): ela vale SOMENTE dentro de UM processo Python. Na Vercel o backend roda em funções
serverless: cada instância tem a própria memória, a plataforma pode atender duas requisições na mesma instância ou em instâncias
diferentes, e instâncias são criadas e descartadas entre requisições. Portanto:
  - mesma instância  -> as operações do mesmo item entram em fila (a segunda relê o item; se já está como pedido, `unchanged`);
  - instâncias diferentes -> NÃO há exclusão mútua: os dois PATCH chegam ao iFood e vale o último gravado por ele. Cada PATCH é
    mínimo (só os campos da operação) e cada operação confere o resultado por leitura posterior, então o portal nunca afirma
    sucesso sem ler o iFood (`not_confirmed`/`altered`/`blocked`); o iFood continua sendo a fonte da verdade.
É aceitável hoje porque a escrita é restrita a Preview, loja de teste, administrador e confirmação humana por operação. NÃO use
esta trava como exclusão mútua para lógica futura (lotes, automações). Nenhuma infraestrutura adicional foi criada nesta etapa;
uma trava distribuída (armazenamento compartilhado, mantendo a portabilidade para AWS) está descrita em HOMOLOGACAO_IFOOD.md §5-E.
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
