"""Implementações EM MEMÓRIA das portas — apenas para testes (dados fictícios)."""
from __future__ import annotations

import copy

from .events import _check


class MemoryUserRepository:
    def __init__(self, users: list[dict], *, writes_enabled: bool = True,
                 capabilities=frozenset({"email", "nome_completo", "telefone"})):
        self._users = {u["id"]: copy.deepcopy(u) for u in users}
        self.writes_enabled = writes_enabled
        self.capabilities = frozenset(capabilities)
        self.writes: list[tuple] = []

    def _match(self, identifier: str) -> list[dict]:
        wanted = identifier.casefold()
        return [u for u in self._users.values()
                if str(u.get("username", "")).casefold() == wanted or str(u.get("email") or "").casefold() == wanted]

    def get_by_login(self, identifier: str) -> dict | None:
        found = self._match(identifier)
        return copy.deepcopy(found[0]) if len(found) == 1 else None

    def get_by_id(self, user_id: int) -> dict | None:
        user = self._users.get(user_id)
        return copy.deepcopy(user) if user else None

    def list_users(self) -> list[dict]:
        return [copy.deepcopy(u) for u in sorted(self._users.values(), key=lambda u: u["username"])]

    def _need(self):
        if not self.writes_enabled:
            from .repository_pg import WritesDisabled
            raise WritesDisabled("escritas não autorizadas")

    def set_password(self, user_id: int, new_hash: str, *, expected_old_hash: str | None) -> bool:
        self._need()
        user = self._users[user_id]
        if expected_old_hash is not None and user["password_hash"] != expected_old_hash:
            return False
        user["password_hash"], user["is_first_login"] = new_hash, False
        self.writes.append(("set_password", user_id))
        return True

    def create_user(self, fields: dict) -> dict:
        self._need()
        uid = max(self._users, default=0) + 1
        row = {"id": uid, "is_active": True, "is_first_login": True, "id_unidades": [], "email": None,
               **copy.deepcopy(fields)}
        self._users[uid] = row
        self.writes.append(("create_user", uid))
        return copy.deepcopy(row)

    def update_user(self, user_id: int, fields: dict) -> bool:
        self._need()
        self._users[user_id].update(copy.deepcopy(fields))
        self.writes.append(("update_user", user_id, tuple(sorted(fields))))
        return True

    def count_active_with_role(self, role_values: list[str]) -> int:
        wanted = {v.lower() for v in role_values}
        return sum(1 for u in self._users.values() if u.get("is_active") is True and str(u.get("role")).lower() in wanted)

    def patch(self, user_id: int, **fields) -> None:        # o "DBA" mexendo no banco
        self._users[user_id].update(fields)


class MemoryUnitRepository:
    def __init__(self, rows: list[dict]):
        self.rows = copy.deepcopy(rows)

    def list_units(self) -> list[dict]:
        return copy.deepcopy(self.rows)


class MemorySecurityStore:
    def __init__(self):
        self._fails: dict[str, list[float]] = {}
        self._locks: dict[str, float] = {}
        self._revoked: dict[tuple, float] = {}
        self._valid_after: dict[int, float] = {}
        self._reset_nb: dict[int, float] = {}

    def add_failure(self, key, now, window):
        recent = [t for t in self._fails.get(key, []) if now - t <= window] + [now]
        self._fails[key] = recent
        return len(recent)

    def failures(self, key, now, window):
        return len([t for t in self._fails.get(key, []) if now - t <= window])

    def locked_until(self, key):
        return self._locks.get(key, 0.0)

    def lock(self, key, until):
        self._locks[key] = until

    def clear(self, key):
        self._fails.pop(key, None)
        self._locks.pop(key, None)

    def revoke_sid(self, uid, sid, until):
        self._revoked[(uid, sid)] = until

    def is_sid_revoked(self, uid, sid, now):
        return self._revoked.get((uid, sid), 0.0) > now

    def valid_after(self, user_id):
        return self._valid_after.get(user_id, 0.0)

    def set_valid_after(self, user_id, ts):
        self._valid_after[user_id] = ts

    def reset_not_before(self, user_id):
        return self._reset_nb.get(user_id, 0.0)

    def set_reset_not_before(self, user_id, ts):
        self._reset_nb[user_id] = ts


class ListEventSink:
    def __init__(self):
        self.events: list[dict] = []

    def emit(self, type_: str, **fields: object) -> None:
        _check(fields)
        self.events.append({"type": type_, **fields})

    def of_type(self, type_: str) -> list[dict]:
        return [e for e in self.events if e["type"] == type_]
