"""Camada HTTP: timeouts, retries com backoff exponencial + jitter, tratamento de 429/5xx e logs sem segredos.

Repete só falhas transitórias (timeout, rede, 429 e 5xx) com backoff; NUNCA repete 4xx (exceto 429), como pede o iFood.
Escritas usam ids gerados pelo cliente (PUT /items é idempotente; categorias/pausas levam `id`), então repetir é seguro.
Nunca registra cabeçalhos, corpo ou URL com IDs.
"""
from __future__ import annotations

import asyncio
import random
import time
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable

import httpx

from .config import IFoodSettings
from .errors import IFoodError
from .events import emit

RETRY_STATUS = {429, 500, 502, 503, 504}


def parse_retry_after(headers: httpx.Headers, now: Callable[[], float] = time.time) -> float | None:
    """Segundos de espera sugeridos pelo servidor (Retry-After em segundos ou data HTTP; X-RateLimit-Reset em
    segundos ou epoch — o formato exato não é garantido pela documentação, então ambos são tratados)."""
    raw = headers.get("retry-after")
    if raw:
        raw = raw.strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(raw).timestamp() - now())
            except (TypeError, ValueError):
                pass
    reset = headers.get("x-ratelimit-reset")
    if reset:
        try:
            value = float(reset.strip())
        except ValueError:
            return None
        return max(0.0, value - now()) if value > 1_000_000_000 else max(0.0, value)
    return None


class Transport:
    def __init__(self, settings: IFoodSettings, *, client: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 jitter: Callable[[], float] = random.random, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._sleep = sleep
        self._jitter = jitter
        self._clock = clock

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            s = self.settings
            self._client = httpx.AsyncClient(
                base_url=s.base_url,
                timeout=httpx.Timeout(connect=s.connect_timeout, read=s.read_timeout, write=10.0, pool=5.0),
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
                follow_redirects=False,                     # nunca seguir redirecionamento com Authorization
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _backoff(self, attempt: int) -> float:
        s = self.settings
        return min(s.backoff_max, s.backoff_base * (2 ** (attempt - 1))) * (0.5 + 0.5 * self._jitter())

    async def send(self, method: str, path: str, *, label: str, headers: dict[str, str] | None = None,
                   params: dict[str, Any] | None = None, data: dict[str, str] | None = None,
                   json: Any = None, content: bytes | None = None) -> httpx.Response:
        """Devolve a resposta final. Status 429/5xx só viram erro depois de esgotar as tentativas; demais
        status (2xx/3xx/4xx) são devolvidos para o chamador mapear."""
        s = self.settings
        started = self._clock()
        last_error: IFoodError | None = None
        for attempt in range(1, s.max_attempts + 1):
            t0 = self._clock()
            wait: float | None = None
            try:
                response = await self._http().request(method, path, headers=headers, params=params, data=data,
                                                      json=json, content=content)
            except httpx.TimeoutException:
                last_error = IFoodError("timeout", "O iFood demorou demais para responder.")
                emit("ifood_http", route=label, attempt=attempt, outcome="timeout", elapsedMs=int((self._clock() - t0) * 1000))
            except httpx.HTTPError as exc:
                last_error = IFoodError("network", "Falha de rede ao falar com o iFood.")
                emit("ifood_http", route=label, attempt=attempt, outcome="network_error", errorType=type(exc).__name__,
                     elapsedMs=int((self._clock() - t0) * 1000))
            else:
                emit("ifood_http", route=label, attempt=attempt, status=response.status_code,
                     elapsedMs=int((self._clock() - t0) * 1000))
                if response.status_code not in RETRY_STATUS:
                    return response
                wait = parse_retry_after(response.headers) if response.status_code == 429 else None
                if response.status_code == 429:
                    last_error = IFoodError("rate_limited", "Limite de requisições do iFood atingido.",
                                            upstream_status=429, retry_after=wait)
                else:
                    last_error = IFoodError("upstream", f"O iFood respondeu com erro {response.status_code}.",
                                            upstream_status=response.status_code)
            if attempt >= s.max_attempts:
                break
            delay = wait if wait is not None else self._backoff(attempt)
            if delay > s.backoff_max or (self._clock() - started) + delay > s.total_budget:
                break                                       # espera longa demais: devolve o erro (com Retry-After)
            emit("ifood_retry", route=label, attempt=attempt, delaySec=round(delay, 2))
            await self._sleep(delay)
        assert last_error is not None
        raise last_error
