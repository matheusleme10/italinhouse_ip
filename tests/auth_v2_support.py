"""Apoio dos testes do login individual (v2). TODOS os dados são FICTÍCIOS; nenhum banco/Blob/rede é usado."""
from __future__ import annotations

import copy

from backend.auth_v2 import passwords as pw
from backend.auth_v2.config import AuthV2Settings
from backend.auth_v2.events import ADMIN_AUDIT_TYPES
from backend.auth_v2.memory import ListEventSink, MemorySecurityStore, MemoryUnitRepository, MemoryUserRepository
from backend.auth_v2.roles import RoleCatalog
from backend.auth_v2.runtime import AuthRuntime
from backend.auth_v2.state import AuditStore, MemoryBackend

PW = {  # senhas de teste (inexistentes fora deste arquivo)
    "matheus_leme": "Super-Admin-Test-1!",
    "ana_admin": "Admin-Test-Senha-2!",
    "fran_franqueado": "Franq-Test-Senha-3!",
    "gabi_gerente": "Gerente-Test-Senha-4!",
    "fabio_func": "Func-Test-Senha-5!",
    "fatima_func": "Func-Test-Senha-6!",
    "sem_lojas": "Sem-Lojas-Test-7!",
    "inativo": "Inativo-Test-Senha-8!",
    "primeiro": "Primeiro-Test-Senha-9!",
    "papel_ruim": "PapelRuim-Test-Senha-1!",
    "rede_gestor": "Rede-Test-Senha-11!",
}


class Clock:
    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _h(user: str) -> str:
    return pw.hash_password(PW[user], fast_for_tests=True)


def make_users() -> list[dict]:
    base = {"is_active": True, "is_first_login": False, "id_unidades": [], "telefone": None}
    rows = [
        {"id": 1, "username": "matheus_leme", "email": "matheus@teste.invalid", "nome_completo": "Matheus Teste", "role": "superadmin"},
        {"id": 2, "username": "ana_admin", "email": "ana@teste.invalid", "nome_completo": "Ana Admin", "role": "ADMIN"},
        {"id": 3, "username": "fran_franqueado", "email": "fran@teste.invalid", "nome_completo": "Fran", "role": "franqueado", "id_unidades": [10, 20]},
        {"id": 4, "username": "gabi_gerente", "email": "gabi@teste.invalid", "nome_completo": "Gabi", "role": "gerente_loja", "id_unidades": [10]},
        {"id": 5, "username": "fabio_func", "email": "fabio@teste.invalid", "nome_completo": "Fabio", "role": "funcionario", "id_unidades": [10]},
        {"id": 6, "username": "fatima_func", "email": "fatima@teste.invalid", "nome_completo": "Fatima", "role": "funcionario", "id_unidades": [10]},
        {"id": 7, "username": "sem_lojas", "email": "semlojas@teste.invalid", "nome_completo": "Sem Lojas", "role": "funcionario", "id_unidades": []},
        {"id": 8, "username": "inativo", "email": "inativo@teste.invalid", "nome_completo": "Inativo", "role": "funcionario", "id_unidades": [10], "is_active": False},
        {"id": 9, "username": "primeiro", "email": "primeiro@teste.invalid", "nome_completo": "Primeiro", "role": "funcionario", "id_unidades": [20], "is_first_login": True},
        {"id": 10, "username": "papel_ruim", "email": "papel@teste.invalid", "nome_completo": "Papel Ruim", "role": "root", "id_unidades": [10]},
    ]
    return [{**base, **r, "password_hash": _h(r["username"])} for r in rows]


def make_units(*, confirmed: bool = True) -> list[dict]:
    """Linhas JÁ normalizadas (como `normalize_unit_row` devolve)."""
    def unit(uid, name, rid, brand="ital", **extra):
        return {"id": uid, "nome_operacional": name, "marca": brand, "ativa": True,
                "identidade_status": "confirmada" if confirmed else "nao_confirmada",
                "id_oficial_tipo": "restaurant_id", "id_oficial": rid, "nomes_alternativos": [],
                "restaurant_id_observado": rid, "uuid_observado": None, "merchant_id_observado": None, **extra}
    return [unit(10, "Ital - Loja A", "1001"), unit(20, "Ital - Loja B", "1002"),
            unit(30, "Green - Loja C", "1003", brand="green"),
            unit(40, "Ital - Loja Inativa", "1004", ativa=False),
            unit(50, "Ital - Sem Confirmacao", "1005", identidade_status="nao_confirmada")]


def make_settings(**overrides) -> AuthV2Settings:
    data = dict(enabled=True, signing_key=b"test-signing-key-0123456789abcdef!!", db={"url": "postgresql://fake"},
                roles=RoleCatalog(), official_id_type="restaurant_id", allow_name_match=True,
                cookie_secure=False, public_url="https://portal.teste.invalid")
    data.update(overrides)
    return AuthV2Settings(**data)


class AuditingSink(ListEventSink):
    """Como `LogEventSink`: guarda os eventos e replica os administrativos na trilha de auditoria."""

    def __init__(self, audit):
        super().__init__()
        self.audit = audit

    def emit(self, type_, **fields):
        super().emit(type_, **fields)
        if type_ in ADMIN_AUDIT_TYPES:
            self.audit.append({"type": type_, **fields})


def make_runtime(*, users=None, units=None, clock=None, writes=True, **settings_overrides) -> AuthRuntime:
    clock = clock or Clock()
    backend = MemoryBackend()
    audit = AuditStore(backend, "t", clock=clock)
    rt = AuthRuntime(make_settings(**settings_overrides),
                     users=MemoryUserRepository(users if users is not None else make_users(), writes_enabled=writes),
                     units=MemoryUnitRepository(units if units is not None else make_units()),
                     security=MemorySecurityStore(), audit=audit, events=AuditingSink(audit), clock=clock)
    rt.backend = backend
    return rt


def payload_fixture() -> dict:
    """Payload no formato real (primeira linha carrega os metadados). Lojas A/B/C + uma sem unidade confirmada."""
    stores = ["Ital - Loja A", "Ital - Loja B", "Green - Loja C", "Ital - Sem Confirmacao", "Loja Desconhecida"]
    def row(store, item, price, status="Pausado"):
        return {"loja": store, "item": item, "status": status, "preco": f"{price:.2f}", "precoNum": price}
    meta = {
        "networkSummary": {"pausedRevenue": 999, "paused": 9},
        "networkHistory": [{"date": "2026-08-08", "pausedRevenue": 999}],
        "unitStats": [{"label": s, "paused": 1} for s in stores],
        "unitHistory": [{"label": s, "date": "2026-08-08", "shift": "Almoço", "pausedRevenue": 100 + i} for i, s in enumerate(stores)],
        "catalogRows": [row(s, "Tiramisu", 25 + i) for i, s in enumerate(stores)],
        "catalogHistory": [row(s, "Tiramisu", 25 + i) for i, s in enumerate(stores)],
        "productHistory": [row(s, "Tiramisu", 25 + i) for i, s in enumerate(stores)],
        "forneriaSummaryHistory": [{"x": 1}],
        "dataShift": "Almoço",
        "catalogCube": {"stores": stores, "items": ["Tiramisu"], "categories": ["Sobremesas"], "dates": ["2026-08-08"],
                        "shifts": ["Almoço"], "records": [[i, 0, 0, 0, 0, 1, 25 + i] for i in range(len(stores))]},
    }
    rows = [{**row(s, "Tiramisu", 25 + i), "extra": s} for i, s in enumerate(stores)]
    rows[0].update(meta)
    return {"rows": rows, "totalRows": len(rows), "uploadedAt": "2026-08-08T10:00:00+00:00"}


def clone(value):
    return copy.deepcopy(value)
