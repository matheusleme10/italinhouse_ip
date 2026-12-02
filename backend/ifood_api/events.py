"""Eventos estruturados (uma linha JSON no stdout, como o resto do backend). Nunca registra segredos."""
from __future__ import annotations

import json
import re
from typing import Any

_FORBIDDEN = re.compile(r"secret|token|password|senha|authorization|cookie|credential|client_?id|bearer", re.I)
_TOKEN_LIKE = re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")  # JWT


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _TOKEN_LIKE.sub("[jwt]", value)[:300]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:300]


def emit(event: str, **fields: Any) -> dict:
    """Recusa (descarta) campos cujo NOME sugira segredo e mascara JWTs nos valores. Retorna o registro emitido."""
    record = {"event": event}
    for key, value in fields.items():
        if _FORBIDDEN.search(key):
            continue
        record[key] = _clean(value)
    print(json.dumps(record, ensure_ascii=False, default=str))
    return record
