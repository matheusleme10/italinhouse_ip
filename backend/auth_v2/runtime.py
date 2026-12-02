"""Montagem (lazy) dos serviços do v2 e acesso global. Nada conecta ao banco/Blob na importação."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable

from .config import AuthV2Settings, ConfigError, load_settings
from .data_scope import AccessScope, build_scope
from .events import LogEventSink
from .identity import RegistryConfig, StableUnitRegistry
from .permissions import AuthzContext
from .repository_pg import PostgresUnitRepository, PostgresUserRepository
from .services.auth_service import AuthService
from .. import hosting
from ..storage import resolve_blob_token
from .state import AuditStore, BlobBackend, LocalFileBackend, StateSecurityStore, UnavailableBackend
from .tokens import SessionPolicy, TokenSigner

UNIT_CACHE_TTL = 30.0


class AuthRuntime:
    def __init__(self, settings: AuthV2Settings, *, users, units, security, audit, events, clock: Callable[[], float] = time.time,
                 mailer: Callable[[str, str, str], bool] | None = None):
        self.settings, self.users, self.units = settings, users, units
        self.security, self.audit, self.events, self.clock = security, audit, events, clock
        self.mailer = mailer
        self.signer = TokenSigner(settings.signing_key) if len(settings.signing_key) >= 32 else None
        self.auth = AuthService(users, security, self.signer, events, settings.roles, clock=clock,
                                policy=SessionPolicy()) if self.signer else None
        self._registry: tuple[float, StableUnitRegistry] | None = None
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- unidades (cache curto)
    def registry(self, *, force: bool = False) -> StableUnitRegistry:
        now = self.clock()
        with self._lock:
            if not force and self._registry and now - self._registry[0] < UNIT_CACHE_TTL:
                return self._registry[1]
        s = self.settings
        cfg = RegistryConfig(official_type=s.official_id_type, allow_name_match=s.allow_name_match)
        try:
            rows = self.units.list_units()
        except Exception:                                  # banco fora: NENHUMA unidade confirmada (falha fechada)
            rows = []
            self.events.emit("unidades_indisponiveis")
        reg = StableUnitRegistry(rows, cfg)
        with self._lock:
            self._registry = (now, reg)
        return reg

    def ctx(self) -> AuthzContext:
        return AuthzContext(self.settings.roles, self.registry())

    def scope(self, user: dict, selected_unit: object = None) -> AccessScope:
        return build_scope(user, self.ctx(), selected_unit)


_RUNTIME: AuthRuntime | None = None
_SETTINGS: AuthV2Settings | None = None
_LOCK = threading.Lock()


def _state_backend(settings: AuthV2Settings):
    token, _source = resolve_blob_token()          # mesma resolução (por estágio) do backend/storage.py
    if token:
        return BlobBackend(token)
    if hosting.is_ephemeral_runtime():
        return UnavailableBackend()                # Preview sem token do Preview etc.: nega, nunca cai em outro store
    return LocalFileBackend(Path(__file__).resolve().parents[2] / "data" / "auth-v2")


def build_runtime(settings: AuthV2Settings, *, mailer=None) -> AuthRuntime:
    backend = _state_backend(settings)
    audit = AuditStore(backend, settings.state_prefix)
    return AuthRuntime(settings, users=PostgresUserRepository(settings), units=PostgresUnitRepository(settings),
                       security=StateSecurityStore(backend, settings.state_prefix), audit=audit,
                       events=LogEventSink(audit), mailer=mailer)


def settings() -> AuthV2Settings:
    global _SETTINGS
    with _LOCK:
        if _SETTINGS is None:
            try:
                _SETTINGS = load_settings()
            except ConfigError:
                _SETTINGS = AuthV2Settings(enabled=False)       # configuração inválida: v2 permanece desligado
        return _SETTINGS


def enabled() -> bool:
    return settings().enabled


def get_runtime(*, mailer=None) -> AuthRuntime | None:
    """None se o v2 está desligado ou mal configurado (nesse caso rotas v2 respondem 503/404 e o legado segue)."""
    global _RUNTIME
    with _LOCK:
        if _RUNTIME is not None:
            return _RUNTIME
    s = settings()
    if not s.enabled or s.startup_problems:
        return None
    rt = build_runtime(s, mailer=mailer)
    with _LOCK:
        _RUNTIME = _RUNTIME or rt
        return _RUNTIME


def set_runtime(rt: AuthRuntime | None) -> None:
    """Injeção para testes (ou reinício controlado)."""
    global _RUNTIME, _SETTINGS
    with _LOCK:
        _RUNTIME = rt
        _SETTINGS = rt.settings if rt else None


def reset() -> None:
    set_runtime(None)
