"""Eventos de segurança/auditoria SEM segredos. Recusa campos com cara de segredo (defesa em profundidade)."""
from __future__ import annotations

import json
import logging
import sys
import time
from typing import Callable

_FORBIDDEN_KEYS = ("password", "senha", "hash", "token", "secret", "cookie", "authorization")
ADMIN_AUDIT_TYPES = frozenset({
    "usuario_criado", "usuario_atualizado", "papel_alterado", "unidades_alteradas", "usuario_suspenso",
    "usuario_reativado", "reset_link_emitido", "sessoes_revogadas_admin", "senha_alterada", "senha_redefinida",
    "conta_bloqueada", "login_ok", "login_falha", "logout", "logout_todas_sessoes", "permissoes_alteradas",
})

log = logging.getLogger("portal.auth_v2")


def _check(fields: dict) -> None:
    for key in fields:
        if any(bad in key.lower() for bad in _FORBIDDEN_KEYS):
            raise ValueError(f"campo proibido em evento de auditoria: {key}")


class LogEventSink:
    """Escreve JSON de uma linha no log (o dreno de logs da Vercel o recolhe) e, se houver, na trilha de auditoria."""

    def __init__(self, audit=None, *, stream=None, clock: Callable[[], float] = time.time):
        self.audit, self.stream, self.clock = audit, stream or sys.stdout, clock

    def emit(self, type_: str, **fields: object) -> None:
        _check(fields)
        record = {"event": f"auth_v2.{type_}", "ts": int(self.clock()), **fields}
        try:
            self.stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self.stream.flush()
        except Exception:                                  # log nunca derruba a requisição
            pass
        if self.audit is not None and type_ in ADMIN_AUDIT_TYPES:
            try:
                self.audit.append({"type": type_, **{k: v for k, v in fields.items()}})
            except Exception:
                log.warning("falha ao gravar trilha de auditoria")
