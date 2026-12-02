"""Armazenamento de estado de segurança e de auditoria do v2 (Vercel Blob em produção/Preview; arquivo local em dev).

Estado guardado (sem nenhum dado sensível; chaves viram SHA-256 nos nomes dos objetos):
  * contadores de falha de login e bloqueios (por conta e por IP);
  * por usuário: `valid_after` (encerrar todas as sessões), `reset_nb` (links de redefinição anteriores caducam)
    e `sid` revogados (logout);
  * trilha de auditoria administrativa (eventos sem senha/hash/token).
LIMITAÇÃO documentada: consistência eventual e corrida de leitura-e-gravação nos contadores. A alternativa robusta
(colunas no PostgreSQL) depende de DDL aprovado pelo responsável pelo banco.
Falha do armazenamento => `StateUnavailable` (o chamador NEGA: falha fechada).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Protocol


class StateUnavailable(RuntimeError):
    pass


class StateBackend(Protocol):
    def read(self, path: str) -> dict | None: ...
    def write(self, path: str, data: dict) -> None: ...


class MemoryBackend:
    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.fail = False

    def read(self, path: str) -> dict | None:
        if self.fail:
            raise StateUnavailable("memória indisponível (teste)")
        d = self.docs.get(path)
        return json.loads(json.dumps(d)) if d is not None else None

    def write(self, path: str, data: dict) -> None:
        if self.fail:
            raise StateUnavailable("memória indisponível (teste)")
        self.docs[path] = json.loads(json.dumps(data))


class LocalFileBackend:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _file(self, path: str) -> Path:
        safe = path.replace("..", "_").lstrip("/")
        return self.root / (safe + ".json")

    def read(self, path: str) -> dict | None:
        f = self._file(path)
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
        except (OSError, ValueError) as exc:
            raise StateUnavailable("leitura do estado local falhou") from exc

    def write(self, path: str, data: dict) -> None:
        f = self._file(path)
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            tmp.replace(f)
        except OSError as exc:
            raise StateUnavailable("gravação do estado local falhou") from exc


class UnavailableBackend:
    """Sem armazenamento configurado em ambiente sem disco persistente: TODA operação falha (o chamador NEGA).
    Evita tanto o disco efêmero (estado diferente por instância) quanto qualquer token herdado do ambiente."""

    def __init__(self, reason: str = "armazenamento do estado de segurança não configurado"):
        self.reason = reason

    def read(self, path: str) -> dict | None:
        raise StateUnavailable(self.reason)

    def write(self, path: str, data: dict) -> None:
        raise StateUnavailable(self.reason)


class BlobBackend:
    """Vercel Blob (acesso PRIVADO, sem cache). O cliente é criado sob demanda."""

    def __init__(self, token: str, client_factory: Callable[[], Any] | None = None):
        self._token = token
        self._factory = client_factory

    def _client(self):
        if self._factory:
            return self._factory()
        if not isinstance(self._token, str) or not self._token.strip():
            # Sem token explícito o SDK procuraria `BLOB_READ_WRITE_TOKEN` no ambiente (pode ser o de produção).
            raise ValueError("token do Blob ausente")
        from vercel.blob import BlobClient
        return BlobClient(token=self._token)

    def read(self, path: str) -> dict | None:
        try:
            from vercel.blob import BlobNotFoundError as not_found
        except Exception:                                              # pragma: no cover
            not_found = ()                                             # type: ignore
        try:
            with self._client() as client:
                result = client.get(path, access="private", use_cache=False)
            content = getattr(result, "content", None)
            if getattr(result, "status_code", 200) != 200 or not isinstance(content, (bytes, bytearray)):
                return None
            return json.loads(bytes(content).decode("utf-8"))
        except not_found:                                              # type: ignore[misc]
            return None
        except Exception as exc:                                       # rede, token, JSON corrompido…
            raise StateUnavailable(type(exc).__name__) from None

    def write(self, path: str, data: dict) -> None:
        try:
            with self._client() as client:
                client.put(path, json.dumps(data, separators=(",", ":")).encode("utf-8"), access="private",
                           content_type="application/json", overwrite=True, cache_control_max_age=0)
        except Exception as exc:
            raise StateUnavailable(type(exc).__name__) from None


def _h(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]


class StateSecurityStore:
    """Implementa `ports.SecurityStore` sobre um `StateBackend`, com cache curto por documento de usuário."""

    def __init__(self, backend: StateBackend, prefix: str = "auth-v2", *, clock: Callable[[], float] = time.time,
                 cache_ttl: float = 3.0):
        self.b, self.prefix, self.clock, self.ttl = backend, prefix.rstrip("/"), clock, cache_ttl
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- util
    def _read(self, path: str, *, cached: bool = False) -> dict:
        now = self.clock()
        if cached:
            with self._lock:
                hit = self._cache.get(path)
                if hit and now - hit[0] < self.ttl:
                    return json.loads(json.dumps(hit[1]))
        doc = self.b.read(path) or {}
        if cached:
            with self._lock:
                self._cache[path] = (now, doc)
        return json.loads(json.dumps(doc))

    def _write(self, path: str, doc: dict) -> None:
        self.b.write(path, doc)
        with self._lock:
            self._cache[path] = (self.clock(), json.loads(json.dumps(doc)))

    def _fail_path(self, key: str) -> str:
        return f"{self.prefix}/fail/{_h(key)}"

    def _user_path(self, uid: int) -> str:
        return f"{self.prefix}/user/{int(uid)}"

    # ---------------------------------------------------------------- força bruta (sem cache: sempre atual)
    def add_failure(self, key: str, now: float, window: int) -> int:
        path = self._fail_path(key)
        doc = self._read(path)
        recent = [t for t in doc.get("t", []) if now - t <= window][-50:] + [now]
        doc["t"] = recent
        self._write(path, doc)
        return len(recent)

    def failures(self, key: str, now: float, window: int) -> int:
        return len([t for t in self._read(self._fail_path(key)).get("t", []) if now - t <= window])

    def locked_until(self, key: str) -> float:
        return float(self._read(self._fail_path(key)).get("lock", 0.0))

    def lock(self, key: str, until: float) -> None:
        path = self._fail_path(key)
        doc = self._read(path)
        doc["lock"] = until
        self._write(path, doc)

    def clear(self, key: str) -> None:
        path = self._fail_path(key)
        if self._read(path):                                           # evita escrita inútil em login normal
            self._write(path, {})

    # ---------------------------------------------------------------- revogação (cache curto)
    def revoke_sid(self, uid: int, sid: str, until: float) -> None:
        path = self._user_path(uid)
        doc = self._read(path)
        now = self.clock()
        revoked = {s: u for s, u in doc.get("revoked", {}).items() if u > now}
        revoked[sid] = until
        doc["revoked"] = dict(list(revoked.items())[-200:])
        self._write(path, doc)

    def is_sid_revoked(self, uid: int, sid: str, now: float) -> bool:
        return self._read(self._user_path(uid), cached=True).get("revoked", {}).get(sid, 0.0) > now

    def valid_after(self, user_id: int) -> float:
        return float(self._read(self._user_path(user_id), cached=True).get("valid_after", 0.0))

    def set_valid_after(self, user_id: int, ts: float) -> None:
        path = self._user_path(user_id)
        doc = self._read(path)
        doc["valid_after"] = ts
        self._write(path, doc)

    def reset_not_before(self, user_id: int) -> float:
        return float(self._read(self._user_path(user_id)).get("reset_nb", 0.0))

    def set_reset_not_before(self, user_id: int, ts: float) -> None:
        path = self._user_path(user_id)
        doc = self._read(path)
        doc["reset_nb"] = ts
        self._write(path, doc)


class AuditStore:
    """Trilha de auditoria administrativa (anexa eventos; guarda os últimos N por mês). Sem segredos."""

    def __init__(self, backend: StateBackend, prefix: str = "auth-v2", *, clock: Callable[[], float] = time.time,
                 max_events: int = 2000):
        self.b, self.prefix, self.clock, self.max = backend, prefix.rstrip("/"), clock, max_events

    def _path(self, ts: float) -> str:
        return f"{self.prefix}/audit/{time.strftime('%Y-%m', time.gmtime(ts))}"

    def append(self, event: dict) -> None:
        ts = self.clock()
        path = self._path(ts)
        doc = self.b.read(path) or {"events": []}
        doc["events"] = (doc.get("events", []) + [{**event, "ts": int(ts)}])[-self.max:]
        self.b.write(path, doc)

    def recent(self, limit: int = 200) -> list[dict]:
        ts = self.clock()
        events: list[dict] = []
        for back in range(3):                                          # mês atual e os 2 anteriores
            moment = ts - back * 31 * 86400
            events = (self.b.read(self._path(moment)) or {}).get("events", []) + events
        return list(reversed(events[-limit:]))
