"""Escopo dos DADOS por unidade (aplicado no BACKEND, antes de serializar a resposta).

Regras:
* Rede total (superadmin/administrador; gestor_rede sem unidades) vê tudo (o financeiro só com `financeiro.ver`).
* Demais perfis recebem SOMENTE linhas de unidades que `id_unidades` autoriza E cuja identidade está confirmada.
  O que não puder ser atribuído a uma unidade confirmada é DESCARTADO (falha fechada) — nunca "escondido no front".
* Peers do ranking, rede e resumos de outras lojas NÃO são enviados a perfis restritos (ranking só entre as
  próprias unidades; ver docs de homologação).
* Financeiro por unidade: sem `financeiro.ver` na unidade, preços de itens pausados e `pausedRevenue` saem zerados
  (mesmo formato da redação legada), inclusive no catalogCube e nos históricos.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

from .identity import StableUnitRegistry
from .permissions import (AuthzContext, authorized_units, effective_permissions, pending_mapping_units,
                          sees_everything)

META_FIELDS = ("networkSummary", "networkHistory", "unitStats", "unitHistory", "dataShift", "catalogRows",
               "catalogHistory", "productHistory", "forneriaSummaryHistory", "catalogCube")


@dataclass(frozen=True)
class AccessScope:
    user: dict
    role: str | None
    network_wide: bool                         # vê a rede inteira (sem filtro por unidade)
    unit_ids: frozenset[int]                   # unidades autorizadas E confirmadas
    financial_units: frozenset[int]            # subconjunto com `financeiro.ver`
    network_financial: bool                    # rede total com `financeiro.ver`
    pending_units: frozenset[int] = frozenset()
    selected_unit: int | None = None           # filtro de tela (validado: precisa estar em unit_ids)
    registry: StableUnitRegistry | None = field(default=None, compare=False)

    @property
    def empty(self) -> bool:
        return not self.network_wide and not self.unit_ids

    def active_units(self) -> frozenset[int]:
        """Unidades que alimentam a resposta (a selecionada, se houver)."""
        if self.selected_unit is not None and self.selected_unit in self.unit_ids:
            return frozenset({self.selected_unit})
        return self.unit_ids


def build_scope(user: dict, ctx: AuthzContext, selected_unit: object = None) -> AccessScope:
    role = ctx.catalog.canonical(user.get("role"))
    network = sees_everything(user, ctx)
    units = authorized_units(user, ctx)
    fin = frozenset(u for u in units if "financeiro.ver" in effective_permissions(user, u, ctx))
    net_fin = network and "financeiro.ver" in effective_permissions(user, None, ctx)
    sel = selected_unit if isinstance(selected_unit, int) and not isinstance(selected_unit, bool) and selected_unit in units else None
    return AccessScope(user, role, network, units, fin, net_fin, pending_mapping_units(user, ctx), sel,
                       ctx.registry if isinstance(ctx.registry, StableUnitRegistry) else None)


class Resolver:
    """Atribui uma linha/entrada de dados a uma unidade confirmada (ID oficial; nome só se habilitado)."""

    def __init__(self, scope: AccessScope):
        self.scope = scope
        self.reg = scope.registry
        self._memo: dict[tuple, int | None] = {}

    def unit_of(self, record: object = None, label: object = None) -> int | None:
        if self.reg is None:
            return None
        rec = record if isinstance(record, dict) else {}
        id_field = self.reg.config.payload_fields.get(self.reg.config.official_type or "", "")
        key = (str(label), str(rec.get(id_field)) if id_field and id_field in rec else None,
               tuple(str(rec.get(f)) for f in self.reg.config.payload_fields.values() if f in rec))
        if key not in self._memo:
            self._memo[key] = self.reg.resolve_row(rec, label)
        return self._memo[key]

    def allowed(self, unit: int | None) -> bool:
        s = self.scope
        if s.network_wide:
            return True
        return unit is not None and unit in s.active_units()

    def financial(self, unit: int | None) -> bool:
        s = self.scope
        if s.network_wide:
            return s.network_financial
        return unit is not None and unit in s.financial_units

    def keep_label(self, label: object, record: object = None) -> bool:
        return self.allowed(self.unit_of(record, label))


# ---------------------------------------------------------------- redação financeira
def _redact_row(row: dict) -> dict:
    safe = dict(row)
    if safe.get("status") == "Pausado":
        safe["preco"] = ""
        safe["precoNum"] = 0
    return safe


def _scope_cube(cube: dict | None, res: Resolver) -> dict | None:
    """Mesma reindexação do legado, para um conjunto de lojas permitido; zera o preço onde não há financeiro."""
    if not isinstance(cube, dict):
        return cube
    stores = cube.get("stores", [])
    allowed = {i for i, s in enumerate(stores) if res.keep_label(s)}
    no_money = {i for i in allowed if not res.financial(res.unit_of(None, stores[i]))}
    records = [r for r in cube.get("records", []) if isinstance(r, list) and len(r) >= 7 and r[0] in allowed]
    dims = ["stores", "items", "categories", "dates", "shifts"]
    used = [{r[p] for r in records} for p in range(5)]
    maps = [{old: new for new, old in enumerate(sorted(ix))} for ix in used]
    out = []
    for r in records:
        new = [*(maps[p][r[p]] for p in range(5)), *r[5:]]
        if r[0] in no_money and new[5] == 1:
            new[6] = 0
        out.append(new)
    return {**cube, **{d: [cube.get(d, [])[i] for i in sorted(ix)] for d, ix in zip(dims, used)}, "records": out}


def _filter_entries(entries: Iterable | None, res: Resolver, key: str, *, money_field: str | None = None) -> list:
    out = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        label = entry.get(key) if key in entry else entry.get("label") or entry.get("loja")
        unit = res.unit_of(entry, label)
        if not res.allowed(unit):
            continue
        item = dict(entry)
        if money_field and not res.financial(unit) and money_field in item:
            item[money_field] = 0
        out.append(item)
    return out


def _redact_catalog_entry(entry: dict, res: Resolver) -> dict | None:
    unit = res.unit_of(entry, entry.get("loja") or entry.get("label"))
    if not res.allowed(unit):
        return None
    return dict(entry) if res.financial(unit) else _redact_row(entry)


def _scope_meta(meta: dict, res: Resolver) -> dict:
    s = res.scope
    out = dict(meta)
    if not s.network_wide:
        out["networkHistory"], out["networkSummary"], out["forneriaSummaryHistory"] = [], None, []
    elif not s.network_financial:
        out["networkSummary"] = None                                     # totais da rede trazem receita
        out["networkHistory"] = [{**e, "pausedRevenue": 0} if isinstance(e, dict) else e for e in meta.get("networkHistory", [])]
    out["unitStats"] = _filter_entries(meta.get("unitStats"), res, "label")
    out["unitHistory"] = _filter_entries(meta.get("unitHistory"), res, "label", money_field="pausedRevenue")
    for field_name in ("catalogRows", "catalogHistory", "productHistory"):
        out[field_name] = [e for e in (_redact_catalog_entry(x, res) for x in meta.get(field_name, []) if isinstance(x, dict)) if e]
    if meta.get("catalogCube") is not None:
        out["catalogCube"] = _scope_cube(meta.get("catalogCube"), res)
    return out


def scope_payload(payload: dict, scope: AccessScope) -> dict:
    """/api/data (payload completo: rows + metadados na primeira linha com metadados)."""
    res = Resolver(scope)
    rows = payload.get("rows", [])
    metadata = next((r for r in rows if r.get("networkSummary") or r.get("catalogRows") or r.get("unitHistory")), {})
    scoped_rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        unit = res.unit_of(row, row.get("loja"))
        if not res.allowed(unit):
            continue
        safe = {k: v for k, v in row.items() if k not in META_FIELDS}
        scoped_rows.append(safe if res.financial(unit) else _redact_row(safe))
    meta = _scope_meta({k: metadata.get(k) for k in META_FIELDS if k in metadata}, res)
    if not scoped_rows:
        scoped_rows = [{}]
    scoped_rows[0].update(meta)
    return {**{k: v for k, v in payload.items() if k != "rows"}, "rows": scoped_rows,
            "totalRows": sum(1 for r in scoped_rows if r.get("loja"))}


def scope_summary(summary: dict, scope: AccessScope) -> dict:
    """/api/data/summary (sem catalogCube)."""
    res = Resolver(scope)
    out = dict(summary)
    scoped = _scope_meta({k: summary.get(k) for k in META_FIELDS if k in summary and k != "catalogCube"}, res)
    out.update(scoped)
    return out


def scope_chunk(cube: dict | None, scope: AccessScope) -> dict | None:
    return _scope_cube(cube, Resolver(scope))


def scope_diagnostics(scope: AccessScope, labels: Iterable[object]) -> dict:
    """Só contagens/identificadores (nunca conteúdo) — para o administrador entender por que ninguém recebe dados."""
    res = Resolver(scope)
    unresolved = sorted({str(l) for l in labels if res.unit_of(None, l) is None})
    return {"unidadesAutorizadas": len(scope.unit_ids), "unidadesPendentes": len(scope.pending_units),
            "lojasSemUnidadeConfirmada": len(unresolved)}
