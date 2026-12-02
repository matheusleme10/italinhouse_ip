"""Auditoria das ESCRITAS no iFood (homologação do Catalog).

Cada operação gera: (1) eventos estruturados no stdout (`ifood_write_audit`: início e fim, sem corpo) e (2) um registro
completo (quem, quando, em qual loja, endpoint, corpo enviado, status/código devolvidos, duração) gravado como um objeto
PRIVADO por operação no armazenamento de objetos do portal (`ifood-audit/AAAAMMDD/HHMMSS-<id>.json`), pela camada
`backend/storage.py` (portável: Blob hoje, S3 amanhã). Um objeto por operação evita corrida de leitura-e-gravação.

A gravação do registro é "melhor esforço": se o armazenamento estiver indisponível a operação segue, o eventos do stdout
permanecem e o retorno informa `auditPersisted: false`. Nunca entram segredos: só o que o portal enviou/recebeu do Catalog.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from .events import emit

PREFIX = "ifood-audit/"
MAX_BODY_CHARS = 20_000


def _trim(value: Any) -> Any:
    """Limita o tamanho do que vai para o registro (corpos de lote podem ser grandes)."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)[:MAX_BODY_CHARS]
    if len(encoded) <= MAX_BODY_CHARS:
        return value
    return {"truncated": True, "preview": encoded[:MAX_BODY_CHARS]}


class AuditTrail:
    def __init__(self, store_factory: Callable[[], Any] | None = None, *, wall_clock: Callable[[], float] = time.time):
        self._store_factory = store_factory
        self._wall = wall_clock

    def storage_available(self) -> bool:
        return bool(self._store_factory and self._store_factory() is not None)

    def start(self, *, actor: str, stage: str, action: str, merchant_id: str, method: str, endpoint: str, request: Any,
              deliberate_invalid: bool = False) -> dict:
        now = datetime.fromtimestamp(self._wall(), tz=timezone.utc)
        record = {"opId": uuid.uuid4().hex[:16], "startedAt": now.isoformat(), "actor": actor, "stage": stage or "unknown",
                  "action": action, "merchantId": merchant_id, "method": method, "endpoint": endpoint,
                  "request": _trim(request), "deliberateInvalid": deliberate_invalid}
        emit("ifood_write_audit", phase="started", opId=record["opId"], actor=actor, action=action, merchantId=merchant_id,
             method=method, endpoint=endpoint, stage=record["stage"], deliberateInvalid=deliberate_invalid)
        return record

    def denied(self, *, actor: str, stage: str, action: str, merchant_id: str, reason: str) -> None:
        emit("ifood_write_audit", phase="denied", actor=actor, action=action, merchantId=merchant_id, stage=stage or "unknown",
             reason=reason)

    async def finish(self, record: dict) -> bool:
        finished = datetime.fromtimestamp(self._wall(), tz=timezone.utc)
        record["finishedAt"] = finished.isoformat()
        emit("ifood_write_audit", phase="finished", opId=record["opId"], actor=record["actor"], action=record["action"],
             merchantId=record["merchantId"], outcome=record.get("outcome"), upstreamStatus=record.get("upstreamStatus"),
             upstreamCode=record.get("upstreamCode"), durationMs=record.get("durationMs"))
        return await self._persist(record)

    async def add_verification(self, record: dict, verification: dict) -> bool:
        """Anexa ao MESMO registro da operação o resultado da conferência por leitura posterior, com a resposta de cada leitura
        (só campos de preço/status; nunca cabeçalhos nem credenciais). Regrava o objeto da operação (um objeto por operação)."""
        emit("ifood_write_audit", phase="verified", opId=record["opId"], actor=record["actor"], action=record["action"],
             merchantId=record["merchantId"], verdict=verification.get("verdict"), propagationMs=verification.get("propagationMs"),
             windowMs=verification.get("windowMs"), attempts=verification.get("attempts"), readings=verification.get("readings"))
        return await self._persist({**record, "verification": _trim(verification)})

    async def _persist(self, record: dict) -> bool:
        store = self._store_factory() if self._store_factory else None
        if store is None:
            return False
        started = datetime.fromisoformat(record["startedAt"])
        path = f"{PREFIX}{started:%Y%m%d}/{started:%H%M%S}-{record['opId']}.json"
        try:
            await store.put(path, json.dumps(record, ensure_ascii=False, default=str).encode("utf-8"), content_type="application/json")
        except Exception as error:                                     # noqa: BLE001 — auditoria nunca derruba a operação
            emit("ifood_audit_persist_failed", opId=record["opId"], errorType=type(error).__name__)
            return False
        return True

    async def recent(self, limit: int = 50) -> list[dict]:
        store = self._store_factory() if self._store_factory else None
        if store is None:
            return []
        paths = sorted(await store.list_paths(PREFIX, limit=500), reverse=True)[: max(1, min(limit, 200))]
        records: list[dict] = []
        for raw in await store.get_many(paths):
            if not raw:
                continue
            try:
                records.append(json.loads(raw))
            except ValueError:
                continue
        return sorted(records, key=lambda r: r.get("startedAt", ""), reverse=True)
