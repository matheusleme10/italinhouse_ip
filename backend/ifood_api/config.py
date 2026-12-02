"""Configuração por variáveis de ambiente (NENHUM valor padrão sensível; nada de credencial no código)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlparse

DEFAULT_BASE_URL = "https://merchant-api.ifood.com.br"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_TRUE = {"1", "true", "yes", "on", "sim"}


class IFoodConfigError(ValueError):
    pass


def _num(env: Mapping[str, str], name: str, default: float, lo: float, hi: float) -> float:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise IFoodConfigError(f"{name} deve ser numérico") from exc
    return min(max(value, lo), hi)


@dataclass(frozen=True)
class IFoodSettings:
    client_id: str = field(default="", repr=False)
    client_secret: str = field(default="", repr=False)
    base_url: str = DEFAULT_BASE_URL
    connect_timeout: float = 5.0
    read_timeout: float = 20.0
    max_attempts: int = 3
    backoff_base: float = 0.5
    backoff_max: float = 8.0
    total_budget: float = 25.0              # teto de tempo por chamada lógica (funções serverless têm limite)
    token_margin: float = 120.0             # renova o token com esta folga antes de expirar
    snapshot_ttl: float = 30.0              # cache curto de catálogo para proteger o rate limit
    allowed_merchants: frozenset[str] = frozenset()   # vazio = qualquer loja autorizada ao app
    writes_enabled: bool = False            # IFOOD_WRITES_ENABLED: desligado por padrão (escritas só na loja de teste)
    test_merchant_id: str = ""              # IFOOD_TEST_MERCHANT_ID: ÚNICA loja em que escritas são aceitas

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)


def load_settings(env: Mapping[str, str] | None = None) -> IFoodSettings:
    env = os.environ if env is None else env
    base = str(env.get("IFOOD_API_BASE_URL", "")).strip().rstrip("/") or DEFAULT_BASE_URL
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    # O Client Secret só pode ser enviado a um host do iFood, por HTTPS: impede vazamento por configuração errada.
    if parsed.scheme != "https" or not (host == "ifood.com.br" or host.endswith(".ifood.com.br")) or parsed.path not in ("", "/"):
        raise IFoodConfigError("IFOOD_API_BASE_URL deve ser https e pertencer a ifood.com.br")
    allowed = set()
    for name in ("IFOOD_ALLOWED_MERCHANT_IDS", "IFOOD_TEST_MERCHANT_ID"):
        for part in str(env.get(name, "")).split(","):
            part = part.strip().lower()
            if not part:
                continue
            if not UUID_RE.fullmatch(part):
                raise IFoodConfigError(f"{name} contém um ID de loja inválido")
            allowed.add(part)
    test_merchant = str(env.get("IFOOD_TEST_MERCHANT_ID", "")).strip().lower()
    return IFoodSettings(
        client_id=str(env.get("IFOOD_CLIENT_ID", "")).strip(),
        client_secret=str(env.get("IFOOD_CLIENT_SECRET", "")).strip(),
        base_url=base,
        connect_timeout=_num(env, "IFOOD_CONNECT_TIMEOUT", 5.0, 1.0, 30.0),
        read_timeout=_num(env, "IFOOD_READ_TIMEOUT", 20.0, 2.0, 60.0),
        max_attempts=int(_num(env, "IFOOD_MAX_ATTEMPTS", 3, 1, 5)),
        backoff_base=_num(env, "IFOOD_BACKOFF_BASE", 0.5, 0.0, 10.0),
        backoff_max=_num(env, "IFOOD_BACKOFF_MAX", 8.0, 0.5, 30.0),
        total_budget=_num(env, "IFOOD_TOTAL_BUDGET", 25.0, 5.0, 55.0),
        snapshot_ttl=_num(env, "IFOOD_SNAPSHOT_TTL", 30.0, 0.0, 600.0),
        allowed_merchants=frozenset(allowed),
        writes_enabled=str(env.get("IFOOD_WRITES_ENABLED", "")).strip().lower() in _TRUE,
        test_merchant_id=test_merchant,
    )
