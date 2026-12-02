from __future__ import annotations

"""Sincroniza itens ativos/pausados direto do Postgres (schema dados_ifood,
tabela produtos_pausados — alimentada por uma ponte Access -> Postgres fora
deste projeto) para o dashboard.

O dia/turno de cada linha vêm da coluna "data" (quando o item foi observado
de verdade no Access, linha a linha, dia a dia) — não de "atualizado_em"
(que só marca quando a linha chegou no Postgres; a tabela foi carregada de
uma vez só, então "atualizado_em" não serve pra separar por dia).

Não é um endpoint novo no backend: este script reaproveita exatamente o
mesmo caminho que o upload manual de planilha já usa — loga como admin,
busca o payload atual (GET /api/data), mescla os dados novos do Postgres com
o histórico existente (mesma regra de dedup+retenção de src/utils/merge.js,
portada aqui) e reenvia comprimido para POST /api/data/upload. O upload
manual continua funcionando normalmente, como alternativa/backup.

Pensado para rodar 2x ao dia via GitHub Actions
(.github/workflows/sync-postgres.yml), mas também roda manualmente:

    DB_HOST=... DB_PORT=... DB_NAME=... DB_USER=... DB_PASSWORD=... \
    DASHBOARD_PUBLIC_URL=... DASHBOARD_ADMIN_PASSWORD=... \
        python scripts/sync_postgres_pausados.py [--dry-run] [--force]

Guard de frescor: antes de enviar, comparamos a maior "data" real lida agora
com a maior "data" já publicada no dashboard (rows[0].lastSourceDataAt do
snapshot atual). Se não houver nada mais novo, a rodada é abortada sem
upload (evita substituir dados válidos por uma leitura sem novidade). Use
--force para ignorar esse guard manualmente.

Janela: o dashboard mantém uma janela móvel dos últimos WINDOW_MONTHS
meses-calendário (hoje 3), ancorada na maior data REAL disponível nos dados
(não em CURRENT_DATE) — ex.: MAX(data) = 25/09/2026 -> início = 25/06/2026.
Isso é uma subtração de MESES de calendário, não de 90 dias fixos (meses têm
28 a 31 dias, então os dois critérios divergem na maioria dos casos). Mesma
constante em src/utils/merge.js — mude nos dois lugares.

Variáveis de ambiente (ver .env.local.example):
    DB_HOST                   — host do Postgres (schema dados_ifood, tabela produtos_pausados).
    DB_PORT                   — porta do Postgres (opcional, padrão 5432).
    DB_NAME                   — nome do banco.
    DB_USER                   — usuário do banco.
    DB_PASSWORD               — senha do banco.
    DB_SSLMODE                — modo SSL (opcional; defina "require" se o provedor exigir).
    DASHBOARD_PUBLIC_URL       — URL pública do dashboard (a mesma já usada no aviso por e-mail).
    DASHBOARD_ADMIN_PASSWORD   — senha de admin em texto puro (para logar via POST /api/session;
                                  diferente de ADMIN_PASSWORD_HASH, que é o hash usado pelo backend).
"""

import argparse
import calendar
import gzip
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
load_dotenv(ROOT / ".env.local", override=True)

# backend/catalog_chunks.py é só stdlib (sem psycopg2/fastapi) — importável
# daqui sem arrastar dependências do backend para o runtime do GitHub
# Actions. É a fonte única da lógica de particionar/mesclar catalogCube por
# mês-calendário, reaproveitada pelo fluxo novo de publicação em chunks
# (ver publish_chunked_snapshot) para nunca divergir do que o backend espera.
sys.path.insert(0, str(ROOT))
from backend.catalog_chunks import merge_month_cube, months_safe_to_delete, split_cube_by_month  # noqa: E402

BR_TZ = ZoneInfo("America/Sao_Paulo")
# Janela móvel de retenção do dashboard: "últimos 3 meses-calendário",
# ancorada na maior data REAL disponível nos dados (não em CURRENT_DATE) —
# ex.: MAX(data) = 25/09/2026 -> início = 25/06/2026. Mesma janela usada em
# src/utils/merge.js (WINDOW_MONTHS). Não mude só aqui, mude nos dois lugares.
WINDOW_MONTHS = 3
POSTGRES_LOOKBACK_DAYS = 30  # quanto histórico buscar do Postgres a cada rodada (ajustável).

# status "Ativo" no Postgres já vem quase sempre como "Ativo" (ver amostra real
# confirmada em 2026-09), mas aceitamos alguns sinônimos comuns por segurança.
# Qualquer coisa fora dessa lista vira "Pausado" — é o lado seguro: melhor
# reportar um item como pausado por engano do que esconder uma pausa real.
STATUS_ATIVO_ALIASES = {"ativo", "active", "available"}
STATUS_PAUSADO_ALIASES = {"pausado", "paused", "unavailable"}

META_FIELDS = [
    "networkSummary", "networkHistory", "unitStats", "unitHistory",
    "dataShift", "catalogRows", "catalogHistory", "productHistory",
    "forneriaSummaryHistory", "catalogCube",
]


def _env(name: str, required: bool = True, default: str = "") -> str:
    value = os.getenv(name, default).strip()
    if required and not value:
        raise SystemExit(f"Variável de ambiente obrigatória ausente: {name}")
    return value


# ---------------------------------------------------------------------------
# 1) Leitura do Postgres
# ---------------------------------------------------------------------------

def _pg_connection_kwargs() -> dict:
    """Variáveis separadas em vez de uma DATABASE_URL inline — evita o erro de
    parsing (aspas ou espaço sobrando) ao colar uma connection string inteira
    dentro de um secret do GitHub, que foi exatamente o que quebrou antes."""
    kwargs = {
        "host": _env("DB_HOST"),
        "port": _env("DB_PORT", required=False, default="5432"),
        "dbname": _env("DB_NAME"),
        "user": _env("DB_USER"),
        "password": _env("DB_PASSWORD"),
    }
    sslmode = _env("DB_SSLMODE", required=False, default="")
    if sslmode:
        kwargs["sslmode"] = sslmode
    return kwargs


def fetch_postgres_rows(pg_kwargs: dict) -> list[dict]:
    # "data" é quando o item foi observado de verdade no Access, dia a dia —
    # é ela que carrega o histórico real. "atualizado_em" só marca quando a
    # linha chegou no Postgres (a tabela foi criada e carregada de uma vez,
    # então quase todo mundo tem o mesmo atualizado_em). Por isso filtramos e
    # ordenamos por "data", não por "atualizado_em" (era esse o bug).
    # "data" é timestamp SEM timezone (hora local já, do Access), então o
    # corte de N dias também precisa ser um horário local "ingênuo" (sem tz)
    # pra comparar igual.
    since = (datetime.now(BR_TZ) - timedelta(days=POSTGRES_LOOKBACK_DAYS)).replace(tzinfo=None)
    query = """
        SELECT lojas_simple_name, categories_name, rows_name, status, price_value, data
        FROM dados_ifood.produtos_pausados
        WHERE data >= %s
        ORDER BY data
    """
    with psycopg2.connect(**pg_kwargs) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query, (since,))
            return list(cur.fetchall())


def _status_to_ativo_pausado(raw_status) -> str:
    normalized = str(raw_status or "").strip().lower()
    return "Ativo" if normalized in STATUS_ATIVO_ALIASES else "Pausado"


def _shift_from_hour(hour: int) -> str:
    # Mesmo critério já usado em outro lugar do backend
    # (main.py: shift = 'Almoço' if now.hour < 17 else 'Jantar').
    return "Almoço" if hour < 17 else "Jantar"


def build_flat_rows(pg_rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Converte linhas do Postgres no mesmo formato flat usado no resto do
    app: {loja, categoria, item, dia, shift, status, preco, precoNum}.

    dia/turno vêm de "data" (quando o item foi observado de verdade no
    Access, linha a linha) — não de "atualizado_em" (que só diz quando a
    linha chegou no Postgres)."""
    flat_rows: list[dict] = []
    unknown_status: set[str] = set()

    for row in pg_rows:
        loja = (row.get("lojas_simple_name") or "").strip()
        item = (row.get("rows_name") or "").strip()
        observado_em = row.get("data")
        if not loja or not item or not observado_em:
            continue
        raw_status = row.get("status")
        normalized_status = str(raw_status or "").strip().lower()
        if normalized_status not in STATUS_ATIVO_ALIASES | STATUS_PAUSADO_ALIASES:
            unknown_status.add(str(raw_status))
        preco = float(row.get("price_value") or 0)
        flat_rows.append({
            "loja": loja,
            "categoria": (row.get("categories_name") or "").strip() or "Sem categoria",
            "item": item,
            "dia": observado_em.date().isoformat(),
            "shift": _shift_from_hour(observado_em.hour),
            "status": _status_to_ativo_pausado(raw_status),
            "preco": f"{preco:.2f}".replace(".", ","),
            "precoNum": preco,
        })
    return flat_rows, sorted(unknown_status)


def _dedupe_flat_rows(flat_rows: list[dict]) -> list[dict]:
    """A tabela do Postgres não faz upsert — cada sincronização Access -> Postgres
    insere linhas novas sem apagar as antigas, então a mesma combinação
    (loja, item, dia, turno) pode aparecer dezenas ou centenas de vezes na
    janela de leitura (uma vez por lote de sincronização). Sem isso,
    build_cube_and_history conta cada duplicata como um item a mais (inflando
    totalItems/pausedItems) e o catalogCube fica com um registro por linha
    bruta em vez de um por combinação — foi isso que deixou o payload gigante
    e o dashboard lento. Como pg_rows já vem ORDER BY data, a última
    ocorrência de cada chave (mesmo dia+turno) é sempre o estado mais
    recente, então bastar sobrescrever por chave já preserva 'o valor mais
    novo vence'."""
    deduped: dict[str, dict] = {}
    for row in flat_rows:
        key = f"{row['loja']}|{row['categoria']}|{row['item']}|{row['dia']}|{row['shift']}"
        deduped[key] = row
    return list(deduped.values())


# ---------------------------------------------------------------------------
# 2) catalogCube + networkHistory + unitHistory
#    (mesmo formato/algoritmo de src/utils/pivot-cache.js::parsePivotCatalog)
# ---------------------------------------------------------------------------

def _dictionary_index(value, values: list, indexes: dict) -> int:
    key = str(value or "")
    if key in indexes:
        return indexes[key]
    index = len(values)
    values.append(key)
    indexes[key] = index
    return index


def build_cube_and_history(flat_rows: list[dict]) -> dict:
    stores: list[str] = []
    items: list[str] = []
    categories: list[str] = []
    dates: list[str] = []
    shifts: list[str] = []
    store_idx: dict = {}
    item_idx: dict = {}
    cat_idx: dict = {}
    date_idx: dict = {}
    shift_idx: dict = {}

    records: list[list] = []
    network_map: dict[tuple, dict] = {}
    unit_map: dict[tuple, dict] = {}

    for row in flat_rows:
        s = _dictionary_index(row["loja"], stores, store_idx)
        i = _dictionary_index(row["item"], items, item_idx)
        c = _dictionary_index(row["categoria"], categories, cat_idx)
        d = _dictionary_index(row["dia"], dates, date_idx)
        sh = _dictionary_index(row["shift"], shifts, shift_idx)
        paused = 1 if row["status"] == "Pausado" else 0
        price = row["precoNum"]
        records.append([s, i, c, d, sh, paused, price])

        network_key = (d, sh)
        network_entry = network_map.setdefault(network_key, {
            "date": row["dia"], "shift": row["shift"],
            "activeItems": 0, "pausedItems": 0, "totalItems": 0, "pausedRevenue": 0.0,
        })
        network_entry["totalItems"] += 1
        if paused:
            network_entry["pausedItems"] += 1
            network_entry["pausedRevenue"] += price
        else:
            network_entry["activeItems"] += 1

        unit_key = (s, d, sh)
        unit_entry = unit_map.setdefault(unit_key, {
            "label": row["loja"], "date": row["dia"], "shift": row["shift"],
            "active": 0, "paused": 0, "total": 0, "pausedRevenue": 0.0,
        })
        unit_entry["total"] += 1
        if paused:
            unit_entry["paused"] += 1
            unit_entry["pausedRevenue"] += price
        else:
            unit_entry["active"] += 1

    network_history = [
        {
            **entry,
            "activePct": (entry["activeItems"] / entry["totalItems"]) if entry["totalItems"] else 0,
            "pausedPct": (entry["pausedItems"] / entry["totalItems"]) if entry["totalItems"] else 0,
        }
        for entry in network_map.values()
    ]
    unit_history = [
        {**entry, "pausedPct": (entry["paused"] / entry["total"]) if entry["total"] else 0}
        for entry in unit_map.values()
    ]

    return {
        "catalogCube": {
            "version": 1, "stores": stores, "items": items, "categories": categories,
            "dates": dates, "shifts": shifts, "records": records,
        },
        "networkHistory": network_history,
        "unitHistory": unit_history,
    }


# ---------------------------------------------------------------------------
# 3) Merge (porta fiel de src/utils/merge.js::mergeRows)
# ---------------------------------------------------------------------------

def _row_key(row: dict) -> str:
    return f"{row.get('loja')}|{row.get('categoria')}|{row.get('item')}|{row.get('dia')}|{row.get('shift') or ''}"


def _merge_history(existing: list | None, incoming: list | None, key_of) -> list:
    merged: dict[str, dict] = {}
    for entry in existing or []:
        merged[key_of(entry)] = entry
    for entry in incoming or []:
        merged[key_of(entry)] = entry
    return list(merged.values())


def _merge_catalog_cube(old_cube: dict | None, new_cube: dict | None) -> dict | None:
    if not old_cube or not old_cube.get("records"):
        return new_cube
    if not new_cube or not new_cube.get("records"):
        return old_cube

    stores: list[str] = []
    items: list[str] = []
    categories: list[str] = []
    dates: list[str] = []
    shifts: list[str] = []
    store_idx: dict = {}
    item_idx: dict = {}
    cat_idx: dict = {}
    date_idx: dict = {}
    shift_idx: dict = {}
    merged: dict[str, list] = {}

    def ingest(cube: dict) -> None:
        for record in cube["records"]:
            s, i, c, d, sh, paused, price = record
            store = cube["stores"][s]
            item = cube["items"][i]
            category = cube["categories"][c]
            dt = cube["dates"][d]
            shift = cube["shifts"][sh]
            key = f"{store}|{item}|{dt}|{shift}"
            merged[key] = [
                _dictionary_index(store, stores, store_idx),
                _dictionary_index(item, items, item_idx),
                _dictionary_index(category, categories, cat_idx),
                _dictionary_index(dt, dates, date_idx),
                _dictionary_index(shift, shifts, shift_idx),
                paused,
                price,
            ]

    ingest(old_cube)
    ingest(new_cube)  # novo por último: em empate de chave, o novo vence.

    return {
        "version": 1, "stores": stores, "items": items, "categories": categories,
        "dates": dates, "shifts": shifts, "records": list(merged.values()),
    }


def _max_date(*lists: list) -> str | None:
    best = ""
    for values in lists:
        for value in values or []:
            text = str(value or "")
            if text and text > best:
                best = text
    return best or None


def _cutoff_from(latest: str | None, months: int) -> str | None:
    """Subtrai MESES de calendário (não dias) de `latest` — ex.:
    _cutoff_from('2026-09-25', 3) -> '2026-06-25'. Espelha cutoffFrom em
    src/utils/merge.js: quando o dia do mês não existe no mês de destino
    (ex.: 31/03 - 1 mês -> fevereiro não tem dia 31), usamos o último dia
    válido daquele mês em vez de deixar o Python "estourar" pro mês seguinte."""
    if not latest:
        return None
    try:
        parsed = datetime.strptime(latest, "%Y-%m-%d").date()
    except ValueError:
        return None
    total_months = (parsed.year * 12 + (parsed.month - 1)) - months
    year, month = divmod(total_months, 12)
    month += 1
    last_day_of_target_month = calendar.monthrange(year, month)[1]
    day = min(parsed.day, last_day_of_target_month)
    return date(year, month, day).isoformat()


def merge_payload(
    current_payload: dict,
    incoming_rows: list[dict],
    incoming_extra: dict,
    source_data_at: str | None = None,
) -> dict:
    existing_rows = list(current_payload.get("rows") or [])
    # Cópia rasa ANTES do laço de baixo — mesmo bug já documentado e corrigido
    # em src/utils/merge.js: old_meta pode ser o MESMO objeto (mesma
    # referência) que já está dentro de `rows`. Se não copiarmos agora, o
    # laço abaixo (que apaga os campos de histórico de todas as linhas antes
    # de recolocá-los só na linha [0]) apaga também o catalogCube/histórico
    # antigo antes de conseguirmos lê-lo — e a mesclagem "esquece"
    # silenciosamente tudo que já estava salvo.
    old_meta = dict(existing_rows[0]) if existing_rows else {}

    merged_map: dict[str, dict] = {}
    for row in existing_rows:
        merged_map[_row_key(row)] = row
    for row in incoming_rows:
        merged_map[_row_key(row)] = row
    rows = list(merged_map.values())
    if not rows:
        raise SystemExit("Merge resultou em zero linhas — abortando para não sobrescrever a base com algo vazio.")

    for row in rows:
        for field in META_FIELDS:
            row.pop(field, None)

    network_history = _merge_history(
        old_meta.get("networkHistory"), incoming_extra.get("networkHistory"),
        lambda e: f"{e.get('date')}|{e.get('shift') or ''}",
    )
    unit_history = _merge_history(
        old_meta.get("unitHistory"), incoming_extra.get("unitHistory"),
        lambda e: f"{e.get('label')}|{e.get('date')}|{e.get('shift') or ''}",
    )
    catalog_cube = _merge_catalog_cube(old_meta.get("catalogCube"), incoming_extra.get("catalogCube"))

    latest = _max_date(
        [e.get("date") for e in network_history],
        [e.get("date") for e in unit_history],
        [row.get("dia") for row in rows],
    )
    cutoff = _cutoff_from(latest, WINDOW_MONTHS)

    if cutoff:
        rows = [row for row in rows if not row.get("dia") or row["dia"] >= cutoff]
        if not rows:
            rows = list(merged_map.values())[:1]  # nunca fica vazio

    def within(value: str | None) -> bool:
        return not cutoff or not value or value >= cutoff

    final_network_history = [e for e in network_history if within(e.get("date"))]
    final_unit_history = [e for e in unit_history if within(e.get("date"))]
    final_catalog_history = [
        e for e in (old_meta.get("catalogHistory") or old_meta.get("catalogRows") or [])
        if within(e.get("dia"))
    ]
    final_product_history = [e for e in (old_meta.get("productHistory") or []) if within(e.get("dia"))]
    final_forneria_history = [
        e for e in (old_meta.get("forneriaSummaryHistory") or []) if within(e.get("date"))
    ]
    final_catalog_cube = catalog_cube
    if catalog_cube and cutoff:
        final_catalog_cube = {
            **catalog_cube,
            "records": [
                record for record in catalog_cube["records"]
                if within(catalog_cube["dates"][record[3]])
            ],
        }

    rows[0]["networkSummary"] = old_meta.get("networkSummary")
    rows[0]["networkHistory"] = final_network_history
    rows[0]["unitHistory"] = final_unit_history
    rows[0]["catalogHistory"] = final_catalog_history
    rows[0]["productHistory"] = final_product_history
    rows[0]["forneriaSummaryHistory"] = final_forneria_history
    rows[0]["catalogCube"] = final_catalog_cube
    rows[0]["unitStats"] = old_meta.get("unitStats") or []
    rows[0]["dataShift"] = old_meta.get("dataShift")
    rows[0]["catalogRows"] = old_meta.get("catalogRows") or []
    # Carimbo do guard de frescor (ver _latest_source_timestamp / main): a
    # maior "data" real vista nesta leitura do Postgres. Não é o horário de
    # sincronização (uploadedAt, que é "agora") — é o dado em si. Preservamos
    # o valor antigo se esta rodada não trouxe nada novo (source_data_at=None).
    rows[0]["lastSourceDataAt"] = source_data_at or old_meta.get("lastSourceDataAt")

    return {"rows": rows, "totalRows": len(rows), "uploadedAt": datetime.now(timezone.utc).isoformat()}


# ---------------------------------------------------------------------------
# 4) HTTP: login admin + GET /api/data + POST /api/data/upload
#    (o mesmo caminho que o upload manual pelo navegador já usa)
# ---------------------------------------------------------------------------

def automation_credential() -> str:
    """Credencial das automações. Preferência: token de SERVIÇO (DASHBOARD_SERVICE_TOKEN, login individual v2);
    sem ele, mantém o comportamento legado (DASHBOARD_ADMIN_PASSWORD, obrigatória)."""
    service_token = os.getenv("DASHBOARD_SERVICE_TOKEN", "").strip()
    return service_token or _env("DASHBOARD_ADMIN_PASSWORD")


def login(session: requests.Session, base_url: str, password: str) -> None:
    if os.getenv("DASHBOARD_SERVICE_TOKEN", "").strip() and password == os.getenv("DASHBOARD_SERVICE_TOKEN", "").strip():
        # Identidade de serviço (v2): Bearer em todas as chamadas; não existe login por senha compartilhada.
        session.headers["Authorization"] = f"Bearer {password}"
        return
    response = session.post(f"{base_url}/api/session", json={"password": password}, timeout=30)
    response.raise_for_status()
    if response.json().get("role") != "admin":
        raise SystemExit("Login não retornou papel admin — confira DASHBOARD_ADMIN_PASSWORD.")


def _latest_source_timestamp(pg_rows: list[dict]) -> datetime | None:
    """Maior "data" (timestamp real de observação, sem timezone) entre as
    linhas lidas do Postgres nesta rodada — o sinal de frescor do guard, bem
    diferente de "agora" (uploadedAt). Não usamos atualizado_em: ele só marca
    quando a linha chegou no Postgres, não quando o item foi observado."""
    values = [row.get("data") for row in pg_rows if row.get("data")]
    return max(values) if values else None


def _previous_source_timestamp(current_payload: dict) -> datetime | None:
    rows = current_payload.get("rows") or []
    raw = rows[0].get("lastSourceDataAt") if rows else None
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _guard_allows_upload(
    previous_source_at: datetime | None,
    incoming_source_at: datetime | None,
    force: bool,
) -> bool:
    """Decide se a rodada deve seguir para o upload. Compara o TIMESTAMP
    COMPLETO (data + hora), nunca só a data — por isso um snapshot publicado
    às 15:15 e um novo lido às 20:15 do MESMO dia é aceito normalmente (a
    hora diferencia Almoço de Jantar). Só bloqueia quando o novo timestamp é
    <= o já publicado (nada de fato mais novo, no minuto/segundo)."""
    if force:
        return True
    if not previous_source_at or not incoming_source_at:
        return True
    return incoming_source_at > previous_source_at


def fetch_current_payload(session: requests.Session, base_url: str) -> dict:
    response = session.get(f"{base_url}/api/data", timeout=30)
    response.raise_for_status()
    data = response.json()
    if not data.get("hasData"):
        return {"rows": [], "totalRows": 0}
    return data


MAX_UPLOAD_BYTES = 3_800_000  # margem abaixo do limite de 4 MB do backend (ver backend/main.py)


def _gzip_size(payload: dict, compresslevel: int = 6) -> int:
    return len(gzip.compress(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=compresslevel,
    ))


def _apply_day_cutoff(payload: dict, cutoff: str) -> dict:
    """Reaplica um corte de data sobre um payload JÁ mesclado (mesma lógica
    de retenção de merge_payload) — usado por trim_payload_to_fit pra
    encolher o payload quando ele fica grande demais pra caber num upload
    só."""
    rows = [row for row in payload["rows"] if not row.get("dia") or row["dia"] >= cutoff]
    if not rows:
        rows = payload["rows"][:1]
    meta = payload["rows"][0] if payload["rows"] else {}

    def within(value):
        return not value or value >= cutoff

    network_history = [e for e in (meta.get("networkHistory") or []) if within(e.get("date"))]
    unit_history = [e for e in (meta.get("unitHistory") or []) if within(e.get("date"))]
    catalog_history = [
        e for e in (meta.get("catalogHistory") or meta.get("catalogRows") or []) if within(e.get("dia"))
    ]
    product_history = [e for e in (meta.get("productHistory") or []) if within(e.get("dia"))]
    forneria_history = [e for e in (meta.get("forneriaSummaryHistory") or []) if within(e.get("date"))]
    catalog_cube = meta.get("catalogCube")
    if catalog_cube and catalog_cube.get("records"):
        catalog_cube = {
            **catalog_cube,
            "records": [r for r in catalog_cube["records"] if within(catalog_cube["dates"][r[3]])],
        }

    # Mesmos campos que merge_payload já define em rows[0] — replicado aqui
    # pra um corte extra não deixar nada "pela metade" (ver META_FIELDS).
    rows[0] = {
        **rows[0],
        "networkSummary": meta.get("networkSummary"),
        "networkHistory": network_history,
        "unitHistory": unit_history,
        "catalogHistory": catalog_history,
        "productHistory": product_history,
        "forneriaSummaryHistory": forneria_history,
        "catalogCube": catalog_cube,
        "unitStats": meta.get("unitStats") or [],
        "dataShift": meta.get("dataShift"),
        "catalogRows": meta.get("catalogRows") or [],
        "lastSourceDataAt": meta.get("lastSourceDataAt"),
    }
    return {"rows": rows, "totalRows": len(rows), "uploadedAt": payload.get("uploadedAt")}


def trim_payload_to_fit(payload: dict, max_bytes: int = MAX_UPLOAD_BYTES) -> dict:
    """upload_payload manda o payload inteiro de uma vez, igual o upload
    manual sempre fez. Com o Postgres trazendo o catálogo completo (não só
    os itens pausados) de centenas de lojas/itens por dia, poucas semanas de
    histórico retido já passam do limite de 4 MB comprimido do endpoint
    (ver backend/main.py: upload_compressed_data). Em vez de falhar com 413,
    cortamos os dias mais antigos — um de cada vez, sempre mantendo os mais
    recentes — até caber, e avisamos no log quanto foi cortado, pra não ser
    surpresa silenciosa."""
    dias = sorted({row["dia"] for row in payload["rows"] if row.get("dia")})
    if len(dias) <= 1:
        return payload

    tentativa = payload
    dias_cortados = 0
    while _gzip_size(tentativa) > max_bytes and len(dias) > 1:
        dias = dias[1:]  # derruba o dia mais antigo que sobrou
        tentativa = _apply_day_cutoff(payload, dias[0])
        dias_cortados += 1

    if dias_cortados:
        tamanho_mb = _gzip_size(tentativa) / 1_000_000
        print(
            f"[aviso] payload passou de {max_bytes / 1_000_000:.1f} MB comprimido — "
            f"cortei os {dias_cortados} dia(s) mais antigo(s) pra caber "
            f"(ficou em ~{tamanho_mb:.1f} MB, mantendo a partir de {dias[0]})."
        )
    return tentativa


# ---------------------------------------------------------------------------
# 4b) Publicação em chunks mensais (arquitetura nova) — aditivo ao fluxo
#     legado acima (merge_payload + trim_payload_to_fit + upload_payload),
#     que continua existindo intacto como rollback do frontend antigo. Só o
#     mês (ou os dois meses, numa virada de mês) tocado pelas linhas desta
#     rodada precisa ser buscado, mesclado e republicado — os demais meses
#     já publicados ficam intocados. Retenção física (mês inteiro no Blob)
#     é separada da janela analítica (effectiveFrom/effectiveTo, 3
#     meses-calendário exatos) — nunca deletamos um dia de dentro de um
#     chunk só porque ficou fora da janela; quem aplica o corte exato é o
#     frontend, dia a dia, ao decodificar o cubo combinado.
# ---------------------------------------------------------------------------

def fetch_summary(session: requests.Session, base_url: str) -> dict:
    response = session.get(f"{base_url}/api/data/summary", timeout=30)
    response.raise_for_status()
    data = response.json()
    return data if data.get("hasData") else {}


def fetch_catalog_chunk(session: requests.Session, base_url: str, period: str) -> dict | None:
    response = session.get(f"{base_url}/api/data/catalog-chunk/{period}", timeout=30)
    response.raise_for_status()
    data = response.json()
    return data.get("catalogCube") if data.get("hasData") else None


def upload_catalog_chunk(session: requests.Session, base_url: str, period: str, cube: dict) -> dict:
    compressed = gzip.compress(
        json.dumps(cube, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )
    response = session.post(
        f"{base_url}/api/data/catalog-chunk/{period}/upload",
        data=compressed,
        headers={"Content-Type": "application/gzip"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def upload_summary(session: requests.Session, base_url: str, summary: dict) -> dict:
    compressed = gzip.compress(
        json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )
    response = session.post(
        f"{base_url}/api/data/summary/upload",
        data=compressed,
        headers={"Content-Type": "application/gzip"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def delete_catalog_chunk(session: requests.Session, base_url: str, period: str) -> dict:
    response = session.delete(f"{base_url}/api/data/catalog-chunk/{period}", timeout=30)
    response.raise_for_status()
    return response.json()


def cleanup_old_catalog_chunks(session: requests.Session, base_url: str, summary: dict) -> list[str]:
    """Limpeza de retenção — chamada só DEPOIS que publish_chunked_snapshot
    já publicou chunks+summary com sucesso. Só apaga meses estritamente
    anteriores ao mês de effectiveFrom (ver months_safe_to_delete); cada
    falha ao apagar é isolada e best-effort — nunca invalida a
    sincronização, que já está correta e publicada nesse ponto.

    Não republica o summary sem as entradas apagadas: o manifest pode
    continuar listando um período já apagado até a próxima publicação — o
    endpoint de leitura do chunk simplesmente devolve hasData=false para
    ele, e o frontend já trata isso como "sem dado nesse mês" (ver
    combineCatalogCubes, que ignora cubos nulos), nunca como erro."""
    candidates = months_safe_to_delete(summary.get("chunks", {}).keys(), summary.get("effectiveFrom"))
    deleted = []
    for period in candidates:
        try:
            delete_catalog_chunk(session, base_url, period)
        except Exception as error:  # noqa: BLE001 — best-effort, nunca propaga
            print(f"[aviso] não foi possível apagar o chunk antigo '{period}' (não crítico): {error}")
            continue
        deleted.append(period)
    return deleted


def publish_chunked_snapshot(
    session: requests.Session,
    base_url: str,
    flat_rows: list[dict],
    extra: dict,
    source_data_at: str | None,
) -> dict:
    """Publica esta rodada na arquitetura nova (chunks mensais + summary),
    além (não em vez) do upload legado já feito por upload_payload. Publicação
    atômica NA PRÁTICA: publica todos os chunks tocados primeiro; se qualquer
    um falhar, uma exceção sobe e o summary NUNCA é publicado (o chamador em
    main() decide o que fazer com a exceção — nunca derruba a sincronização
    legada, que já terminou antes desta função ser chamada)."""
    new_chunks = split_cube_by_month(extra.get("catalogCube"))
    existing_summary = fetch_summary(session, base_url)
    manifest = dict(existing_summary.get("chunks") or {})
    now_iso = datetime.now(timezone.utc).isoformat()

    for period, new_cube in new_chunks.items():
        existing_cube = fetch_catalog_chunk(session, base_url, period)
        merged_cube = merge_month_cube(existing_cube, new_cube)
        upload_catalog_chunk(session, base_url, period, merged_cube)  # levanta em caso de falha — para aqui, sem tocar no summary
        manifest[period] = {"updatedAt": now_iso, "recordCount": len(merged_cube.get("records", []))}

    merged_network_history = _merge_history(
        existing_summary.get("networkHistory"), extra.get("networkHistory"),
        lambda e: f"{e.get('date')}|{e.get('shift') or ''}",
    )
    merged_unit_history = _merge_history(
        existing_summary.get("unitHistory"), extra.get("unitHistory"),
        lambda e: f"{e.get('label')}|{e.get('date')}|{e.get('shift') or ''}",
    )
    latest = _max_date(
        [e.get("date") for e in merged_network_history],
        [e.get("date") for e in merged_unit_history],
    )
    cutoff = _cutoff_from(latest, WINDOW_MONTHS)

    def within(value: str | None) -> bool:
        return not cutoff or not value or value >= cutoff

    final_network_history = [e for e in merged_network_history if within(e.get("date"))]
    final_unit_history = [e for e in merged_unit_history if within(e.get("date"))]

    summary = {
        "networkSummary": existing_summary.get("networkSummary"),
        "networkHistory": final_network_history,
        "unitHistory": final_unit_history,
        "unitStats": existing_summary.get("unitStats") or [],
        "dataShift": existing_summary.get("dataShift"),
        "lastSourceDataAt": source_data_at or existing_summary.get("lastSourceDataAt"),
        "uploadedAt": now_iso,
        "effectiveFrom": cutoff,
        "effectiveTo": latest,
        "chunks": manifest,
    }
    upload_summary(session, base_url, summary)
    return summary


def upload_payload(session: requests.Session, base_url: str, payload: dict) -> dict:
    compressed = gzip.compress(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )
    response = session.post(
        f"{base_url}/api/data/upload",
        data=compressed,
        headers={"Content-Type": "application/gzip"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Busca e mescla os dados, mas não envia nada para o dashboard — só mostra o resumo.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Ignora o guard de frescor e sincroniza mesmo sem dado novo no Postgres (uso manual/depuração).",
    )
    args = parser.parse_args()

    pg_kwargs = _pg_connection_kwargs()
    base_url = _env("DASHBOARD_PUBLIC_URL").rstrip("/")
    admin_password = automation_credential()

    print(f"Buscando linhas dos últimos {POSTGRES_LOOKBACK_DAYS} dias no Postgres...")
    pg_rows = fetch_postgres_rows(pg_kwargs)
    if not pg_rows:
        print("Nenhuma linha encontrada no Postgres nessa janela — nada a sincronizar.")
        return 0
    print(f"  {len(pg_rows)} linha(s) lida(s) do Postgres.")

    flat_rows, unknown_status = build_flat_rows(pg_rows)
    if unknown_status:
        print(f"[aviso] valores de status não reconhecidos (tratados como Pausado): {unknown_status}")
    linhas_brutas = len(flat_rows)
    flat_rows = _dedupe_flat_rows(flat_rows)
    if linhas_brutas != len(flat_rows):
        print(
            f"  {linhas_brutas} linha(s) bruta(s) do Postgres -> "
            f"{len(flat_rows)} combinação(ões) única(s) de loja+item+dia+turno "
            "(Postgres não faz upsert, então cada lote de sincronização insere "
            "linhas repetidas — mantivemos sempre a mais recente)."
        )
    extra = build_cube_and_history(flat_rows)
    print(
        f"  {len(extra['catalogCube']['stores'])} loja(s), "
        f"{len(extra['catalogCube']['items'])} item(ns), "
        f"{len(extra['catalogCube']['dates'])} dia(s) distintos nesta leitura."
    )

    incoming_source_at = _latest_source_timestamp(pg_rows)

    with requests.Session() as session:
        login(session, base_url, admin_password)
        current_payload = fetch_current_payload(session, base_url)

        # Guard de frescor: não depende do relógio (não olha "que horas são
        # agora"), e sim do próprio dado — compara a maior "data" real lida
        # agora com a maior "data" já registrada no snapshot anterior do
        # dashboard (rows[0].lastSourceDataAt). Se o Postgres ainda não
        # recebeu nada mais novo que o que já está publicado, não faz sentido
        # gastar um upload (e o risco, ainda que pequeno, de publicar uma
        # leitura parcial) — melhor abortar e avisar no log.
        previous_source_at = _previous_source_timestamp(current_payload)
        print(
            f"Snapshot a enviar: maior 'data' real = {incoming_source_at}; "
            f"snapshot anterior já publicado = {previous_source_at}."
        )
        if not _guard_allows_upload(previous_source_at, incoming_source_at, args.force):
            print(
                "[guard de frescor] Nenhum dado mais novo que o já publicado "
                f"({previous_source_at}) — abortando sem enviar. Use --force para ignorar."
            )
            return 0

        merged_payload = merge_payload(
            current_payload, flat_rows, extra,
            source_data_at=incoming_source_at.isoformat() if incoming_source_at else None,
        )
        merged_payload = trim_payload_to_fit(merged_payload)

        if args.dry_run:
            print(f"[dry-run] Mesclaria para {merged_payload['totalRows']} linha(s) totais — nada foi enviado.")
            return 0

        result = upload_payload(session, base_url, merged_payload)

        # Fluxo novo (chunks mensais + summary) — aditivo, nunca substitui o
        # upload legado acima. Uma falha aqui não derruba a sincronização:
        # o legado (current.json.gz, rollback do frontend antigo) já está
        # publicado nesse ponto. Reaproveita a MESMA sessão logada e os
        # MESMOS flat_rows/extra já computados nesta rodada — sem nova
        # consulta ao Postgres.
        try:
            chunk_summary = publish_chunked_snapshot(
                session, base_url, flat_rows, extra,
                source_data_at=incoming_source_at.isoformat() if incoming_source_at else None,
            )
        except Exception as error:  # noqa: BLE001 — nunca propaga: ver docstring acima
            print(f"[aviso] publicação em chunks (arquitetura nova) falhou: {error}")
        else:
            print(
                f"Publicação em chunks: {len(chunk_summary['chunks'])} bloco(s) mensais no manifest, "
                f"janela efetiva {chunk_summary['effectiveFrom']} -> {chunk_summary['effectiveTo']}."
            )
            # Limpeza de retenção — só depois da publicação ter tido sucesso
            # (acima), e nunca invalida a sincronização se falhar.
            deleted = cleanup_old_catalog_chunks(session, base_url, chunk_summary)
            if deleted:
                print(f"Limpeza de retenção: {len(deleted)} bloco(s) mensais antigos apagados: {', '.join(deleted)}.")

    print(f"Sincronizado: {merged_payload['totalRows']} linha(s) totais no dashboard.")
    print("Resposta do servidor:", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
