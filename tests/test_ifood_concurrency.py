"""Concorrência: duas operações no MESMO item não se sobrepõem (trava por entidade em `concurrency.py`).

Sem a trava, dois administradores clicando ao mesmo tempo leriam o mesmo estado antigo, enviariam dois PATCHs e a conferência de
uma operação poderia ler o resultado da outra. Com a trava, a segunda espera, relê o item e, se ele já está como pedido, não envia
nada. O iFood simulado SUSPENDE de verdade (asyncio.sleep) para as tarefas se intercalarem, como numa rede real.
Tudo offline.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest
from ifood_support import TEST_MERCHANT, FakeClock, MemoryStore, make_runtime
from test_ifood_availability_actions import AVAILABLE, CTX, ITEM, UNAVAILABLE, build_env, seed, status_writes  # noqa: F401  (reuso do mundo simulado)

from backend.ifood_api import concurrency
from backend.ifood_api import runtime as rt_mod
from backend.ifood_api.audit import AuditTrail
from backend.ifood_api.concurrency import ENTITY_LOCKS, KeyedLocks, entity_key
from backend.ifood_api.homologation import Homologation

OTHER_ITEM = "aaaaaaaa-0000-4000-8000-000000000002"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("Teste tentou usar a rede real.")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    rt_mod.set_runtime(None)
    yield
    rt_mod.set_runtime(None)
    assert ENTITY_LOCKS.size() == 0, "a trava deve ser descartada quando ninguém a usa"


def slow_env(delay=0.02):
    """Mesmo mundo de `build_env`, mas com transporte que suspende (as tarefas concorrentes se intercalam)."""
    env = build_env()
    inner = env.fake

    async def slow(request):
        await asyncio.sleep(delay)
        return inner(request)

    rt, _ = make_runtime(slow, writes_enabled=True, test_merchant_id=TEST_MERCHANT)
    clock = FakeClock()
    media = MemoryStore()
    env.svc = Homologation(rt.settings, rt.api, rt.reader, AuditTrail(lambda: media, wall_clock=lambda: 1_700_000_000.0),
                           stage=lambda: "preview", sleep=clock.sleep, clock=clock)
    env.rt, env.media, env.clock = rt, media, clock
    return env


def act(env, action, item=ITEM, **extra):
    from test_ifood_availability_actions import CATALOG
    return env.svc.change_availability(CTX, TEST_MERCHANT, "item", item, {"action": action, "scope": "all", "catalogId": CATALOG, **extra})


# ------------------------------------------------------------------ a trava em si
def test_keyed_lock_serializes_the_same_key_reports_waiting_and_cleans_up():
    async def scenario():
        locks, order = KeyedLocks(), []

        async def worker(name, hold):
            async with locks.hold(("m", "i")) as waited:
                order.append(f"{name}:in:{waited}")
                await asyncio.sleep(hold)
                order.append(f"{name}:out")

        await asyncio.gather(worker("a", 0.03), worker("b", 0.0))
        return order, locks.size()

    order, size = asyncio.run(scenario())
    assert order == ["a:in:False", "a:out", "b:in:True", "b:out"]     # b só entra depois de a sair e sabe que esperou
    assert size == 0


def test_keyed_lock_does_not_block_different_keys():
    async def scenario():
        locks, events = KeyedLocks(), []

        async def worker(key):
            async with locks.hold(key) as waited:
                events.append((key, waited))
                await asyncio.sleep(0.02)

        await asyncio.gather(worker(("m", "1")), worker(("m", "2")))
        return events

    assert sorted(asyncio.run(scenario())) == [(("m", "1"), False), (("m", "2"), False)]


def test_keyed_lock_is_released_when_the_operation_fails():
    async def scenario():
        locks = KeyedLocks()
        with pytest.raises(RuntimeError):
            async with locks.hold("k"):
                raise RuntimeError("falha no meio da escrita")
        async with locks.hold("k") as waited:
            return waited, locks.busy("k")

    waited, busy = asyncio.run(scenario())
    assert waited is False and busy is True                            # liberada: a próxima não esperou
    assert entity_key("ABC", None, "OPT") == ("abc", "opt") and entity_key("ABC", "I-1") == ("abc", "i-1")


# ------------------------------------------------------------------ pausar/reativar pela listagem
def test_two_simultaneous_reactivations_send_one_patch_and_the_second_reports_nothing_to_change():
    env = slow_env()
    seed(env.store, root=AVAILABLE, default=UNAVAILABLE)                        # pausado só no canal DEFAULT

    async def both():
        return await asyncio.gather(act(env, "reactivate"), act(env, "reactivate"))

    first, second = asyncio.run(both())
    assert len(status_writes(env)) == 1                                         # nada de PATCHs sobrepostos
    assert sorted([first["outcome"], second["outcome"]]) == ["confirmed", "unchanged"]
    assert sorted([first["technical"]["queued"], second["technical"]["queued"]]) == [False, True]
    waited = first if first["technical"]["queued"] else second
    assert waited["outcome"] == "unchanged" and waited["wrote"] is False and waited["ok"] is True
    assert env.store.items[ITEM]["item"]["contextModifiers"][0]["status"] == AVAILABLE


def test_opposite_simultaneous_actions_run_one_after_the_other_and_both_are_confirmed():
    env = slow_env()
    seed(env.store, root=AVAILABLE, default=AVAILABLE)

    async def both():
        return await asyncio.gather(act(env, "pause"), act(env, "reactivate"))

    pause, reactivate = asyncio.run(both())
    sent = [w.body.get("status") or w.body["statusByCatalog"][0]["status"] for w in status_writes(env)]
    assert sent == [UNAVAILABLE, AVAILABLE]                                     # na ordem de chegada, sem intercalar
    assert pause["outcome"] == "confirmed" and reactivate["outcome"] == "confirmed"
    assert env.store.items[ITEM]["item"]["status"] == AVAILABLE


def test_different_items_are_not_serialized_against_each_other():
    env = slow_env()
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE, item_id=OTHER_ITEM, name="Espaguete")

    async def both():
        return await asyncio.gather(act(env, "reactivate"), act(env, "reactivate", item=OTHER_ITEM))

    a, b = asyncio.run(both())
    assert len(status_writes(env)) == 2 and a["technical"]["queued"] is False and b["technical"]["queued"] is False
    assert a["outcome"] == b["outcome"] == "confirmed"


def test_a_failed_write_releases_the_item_for_the_next_operation():
    env = slow_env()
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)
    original = env.fake.patterns[:]
    env.fake.on_re("PATCH", rf".*/items/status", lambda call, m: httpx.Response(500, json={"code": "InternalError", "message": "falha simulada"}))
    env.fake.patterns = list(reversed(env.fake.patterns))                       # a falha vem primeiro
    from backend.ifood_api.errors import IFoodError
    with pytest.raises(IFoodError):
        asyncio.run(act(env, "reactivate"))
    assert ENTITY_LOCKS.size() == 0                                             # liberada mesmo com a falha
    env.fake.patterns = original
    result = asyncio.run(act(env, "reactivate"))
    assert result["outcome"] == "confirmed"


# ------------------------------------------------------------------ escritas de preço/status dos formulários também entram na fila
def test_homologation_form_status_writes_use_the_same_queue():
    env = slow_env()
    seed(env.store, root=UNAVAILABLE, default=UNAVAILABLE)

    async def mixed():
        return await asyncio.gather(env.svc.set_item_status(CTX, TEST_MERCHANT, ITEM, {"status": AVAILABLE}), act(env, "reactivate"))

    asyncio.run(mixed())
    assert ENTITY_LOCKS.size() == 0
    assert env.store.items[ITEM]["item"]["status"] == AVAILABLE
