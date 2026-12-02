"""Registro de unidades por IDENTIDADE ESTÁVEL (`dados_ifood.unidades`). Princípios:

* A unidade é identificada pelo ID INTERNO estável (`unidades.id`, gerado pelo banco, nunca reutilizado) e, para
  casar com os dados, pelo ID OFICIAL confirmado (`id_oficial_tipo` + `id_oficial`).
* NOME NÃO É CREDENCIAL: renomear a loja não muda o acesso; uma loja nova com o mesmo nome (homônima) NÃO herda
  acesso, pois o ID oficial é outro.
* NÃO ASSUMIMOS que `restaurant_id`, `uuid` e `merchant_id` sejam equivalentes. O tipo de ID que vale para
  autorização é UMA escolha explícita (`RegistryConfig.official_type`, vinda de configuração depois que as
  consultas de validação forem analisadas). Enquanto não houver essa escolha, o registro NÃO está pronto e
  NENHUMA autorização por unidade é concedida (falha fechada). Os outros IDs são apenas OBSERVADOS (informativos).
* Só autoriza unidade com: `ativa is True`, `identidade_status == 'confirmada'`, tipo oficial == tipo configurado,
  ID oficial válido e ÚNICO. Duplicidade/conflito bloqueia TODAS as unidades envolvidas.
"""
from __future__ import annotations

import re
import unicodedata
import uuid as _uuid
from dataclasses import dataclass, field
from typing import Iterable, Mapping

OFFICIAL_TYPES = ("restaurant_id", "uuid", "merchant_id")
DEFAULT_PAYLOAD_FIELDS = {"restaurant_id": "restaurantId", "uuid": "uuid", "merchant_id": "merchantId"}
STATUS_CONFIRMED = "confirmada"
_SIMPLE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UUID_TEXT = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def normalize_official_id(id_type: object, value: object) -> str | None:
    """Forma canônica do ID para comparação, ou None se inválido. Nunca adivinha: texto fora do padrão => None."""
    if id_type not in OFFICIAL_TYPES:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if id_type == "uuid":
        if not _UUID_TEXT.fullmatch(text):
            return None
        return str(_uuid.UUID(text))                    # minúsculas, com hífens
    return text if _SIMPLE_ID.fullmatch(text) else None


def normalize_label(value: object) -> str:
    """Chave de comparação de nome de loja: NFC + espaços colapsados + casefold. Usada SÓ no modo de
    compatibilidade (`allow_name_match`); NOME não é credencial e o modo vem desligado."""
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split()).casefold()


def _is_pos_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class RegistryConfig:
    """`official_type=None` (padrão) => registro NÃO pronto => nenhuma autorização por unidade."""
    official_type: str | None = None
    payload_fields: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_PAYLOAD_FIELDS))
    cross_check_observed: bool = True        # linha com outro ID que contradiz o cadastro => bloqueia a linha
    allow_name_match: bool = False           # compatibilidade p/ payload SEM IDs: casa por nome EXATO e ÚNICO


@dataclass(frozen=True)
class UnitIdentity:
    id: int                                  # ID interno estável (PK de dados_ifood.unidades)
    nome_operacional: str
    marca: str
    id_oficial_tipo: str | None
    id_oficial: str | None                   # já normalizado
    nomes_alternativos: tuple[str, ...] = ()
    observed: Mapping[str, str] = field(default_factory=dict)   # IDs apenas OBSERVADOS (não autorizam nada)

    @property
    def trade_name(self) -> str:             # compatibilidade com authz_service.me()
        return self.nome_operacional


class StableUnitRegistry:
    """Interface compatível com `permissions.py` (valid_ids / mapped_unit_ids / unit) + resolução por ID."""

    def __init__(self, rows: Iterable[Mapping], config: RegistryConfig | None = None):
        self.config = config or RegistryConfig()
        self.blocked: list[dict] = []            # {"id":..., "motivo":...}  (diagnóstico para o responsável)
        self._units: dict[int, UnitIdentity] = {}
        self._by_official: dict[str, int] = {}
        self._by_label: dict[str, int] = {}
        self.ready = False
        self.not_ready_reason: str | None = None
        self._load(list(rows))

    # ------------------------------------------------------------------ carga e validação
    def _load(self, rows: list[Mapping]) -> None:
        cfg = self.config
        if cfg.official_type not in OFFICIAL_TYPES:
            self.not_ready_reason = "tipo_de_id_oficial_nao_confirmado"
            self.blocked.extend({"id": r.get("id"), "motivo": self.not_ready_reason} for r in rows if isinstance(r, Mapping))
            return
        if cfg.official_type not in cfg.payload_fields:
            self.not_ready_reason = "campo_do_payload_para_o_tipo_nao_configurado"
            return
        self.ready = True

        id_count: dict[object, int] = {}
        for r in rows:
            if isinstance(r, Mapping):
                id_count[r.get("id")] = id_count.get(r.get("id"), 0) + 1

        candidates: list[tuple[UnitIdentity, Mapping]] = []
        for r in rows:
            reason = self._row_problem(r, id_count)
            if reason:
                self.blocked.append({"id": r.get("id") if isinstance(r, Mapping) else None, "motivo": reason})
                continue
            observed = {}
            for t in OFFICIAL_TYPES:
                n = normalize_official_id(t, r.get(f"{t}_observado"))
                if n is not None:
                    observed[t] = n
            candidates.append((UnitIdentity(
                id=r["id"], nome_operacional=r["nome_operacional"].strip(), marca=str(r.get("marca") or "indefinida"),
                id_oficial_tipo=r["id_oficial_tipo"], id_oficial=normalize_official_id(r["id_oficial_tipo"], r["id_oficial"]),
                nomes_alternativos=tuple(a for a in (r.get("nomes_alternativos") or []) if isinstance(a, str)),
                observed=observed), r))

        seen: dict[str, list[UnitIdentity]] = {}
        for unit, _ in candidates:
            seen.setdefault(unit.id_oficial, []).append(unit)
        for official, units in seen.items():
            if len(units) > 1:                                   # mesmo ID oficial em 2+ unidades: bloqueia todas
                for u in units:
                    self.blocked.append({"id": u.id, "motivo": "id_oficial_duplicado"})
                continue
            unit = units[0]
            self._units[unit.id] = unit
            self._by_official[official] = unit.id
        if cfg.allow_name_match:                                  # índice por nome: nome ambíguo => ninguém o recebe
            labels: dict[str, set[int]] = {}
            for unit in self._units.values():
                for name in (unit.nome_operacional, *unit.nomes_alternativos):
                    key = normalize_label(name)
                    if key:
                        labels.setdefault(key, set()).add(unit.id)
            for key, ids in labels.items():
                if len(ids) == 1:
                    self._by_label[key] = next(iter(ids))
                else:
                    self.blocked.append({"id": sorted(ids), "motivo": "nome_ambiguo_entre_unidades"})

    def _row_problem(self, r: object, id_count: dict) -> str | None:
        if not isinstance(r, Mapping):
            return "linha_invalida"
        if not _is_pos_int(r.get("id")):
            return "id_interno_invalido"
        if id_count.get(r["id"], 0) > 1:
            return "id_interno_duplicado"
        if r.get("ativa") is not True:
            return "unidade_inativa"
        if r.get("identidade_status") != STATUS_CONFIRMED:
            return "identidade_nao_confirmada"
        if r.get("id_oficial_tipo") != self.config.official_type:
            return "tipo_de_id_diferente_do_configurado"
        if normalize_official_id(r.get("id_oficial_tipo"), r.get("id_oficial")) is None:
            return "id_oficial_invalido"
        if not isinstance(r.get("nome_operacional"), str) or not r["nome_operacional"].strip():
            return "nome_operacional_vazio"
        return None

    # ------------------------------------------------------------------ interface usada por permissions.py
    @property
    def valid_ids(self) -> frozenset[int]:
        return frozenset(self._units) if self.ready else frozenset()

    @property
    def mapped_unit_ids(self) -> frozenset[int]:
        return self.valid_ids                      # existir confirmada e ativa == estar "mapeada"

    def unit(self, unit_id: int) -> UnitIdentity | None:
        return self._units.get(unit_id) if self.ready else None

    # ------------------------------------------------------------------ resolução de linhas dos dados
    def resolve(self, record: object) -> int | None:
        """ID interno da unidade a que uma linha/entrada de dados pertence, ou None (bloqueada).
        Usa SOMENTE o campo do ID oficial configurado. NOME não é usado."""
        if not self.ready or not isinstance(record, Mapping):
            return None
        cfg = self.config
        raw = record.get(cfg.payload_fields[cfg.official_type])
        official = normalize_official_id(cfg.official_type, raw)
        unit_id = self._by_official.get(official) if official else None
        if unit_id is None:
            return None
        if cfg.cross_check_observed:                 # outro ID da linha contradiz o cadastro => bloqueia (sem assumir equivalência)
            unit = self._units[unit_id]
            for t, field_name in cfg.payload_fields.items():
                if t == cfg.official_type or field_name not in record:
                    continue
                seen_value = normalize_official_id(t, record.get(field_name))
                known = unit.observed.get(t)
                if known is not None and seen_value is not None and seen_value != known:
                    return None
        return unit_id

    def resolve_label(self, label: object) -> int | None:
        """Modo de compatibilidade (só com `allow_name_match`): nome exato e único => unidade. Senão None."""
        if not self.ready or not self.config.allow_name_match:
            return None
        return self._by_label.get(normalize_label(label))

    def resolve_row(self, record: object, label: object = None) -> int | None:
        """ID quando o registro carrega o ID oficial; senão (e só se habilitado) o nome. Nunca os dois em conflito."""
        if not self.ready:
            return None
        by_id = self.resolve(record)
        if by_id is not None:
            return by_id
        if isinstance(record, Mapping) and self.config.payload_fields[self.config.official_type] in record:
            return None                                  # tem ID e ele não bate: NÃO cai para o nome
        return self.resolve_label(label)

    def unresolved_identifiers(self, records: Iterable[object]) -> list[str]:
        """IDs oficiais presentes nos dados SEM unidade confirmada (só identificadores, nunca conteúdo)."""
        out: set[str] = set()
        if not self.ready:
            return []
        field_name = self.config.payload_fields[self.config.official_type]
        for rec in records:
            if isinstance(rec, Mapping) and self.resolve(rec) is None:
                n = normalize_official_id(self.config.official_type, rec.get(field_name))
                out.add(n if n else "<ausente-ou-invalido>")
        return sorted(out)
