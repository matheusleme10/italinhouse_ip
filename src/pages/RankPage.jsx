import { useState, useMemo } from 'react';
import { C } from '../constants.js';
import { Card } from '../components/ui/Card.jsx';
import { Kpi } from '../components/ui/Kpi.jsx';
import { Ic } from '../components/ui/Icon.jsx';
import { Pill } from '../components/ui/Pill.jsx';
import { EmptyState } from '../components/ui/EmptyState.jsx';
import { PageHeader } from '../components/ui/PageHeader.jsx';
import { brl, formatDateBR } from '../utils/format.js';
import { buildStoreMetrics } from '../utils/analytics.js';
import { isSameStore } from '../utils/stores.js';

function SortIcon({ col, sortCol, sortDir }) {
  if (sortCol !== col) return <span style={{ color: 'var(--text-faint)', fontSize: 10 }}>⇅</span>;
  return <span style={{ color: 'var(--portal-accent)', fontSize: 10 }}>{sortDir === 'asc' ? '▲' : '▼'}</span>;
}

function Th({ col, label, sortCol, sortDir, onSort, right = false }) {
  const active = sortCol === col;
  return (
    <th
      onClick={() => onSort(col)}
      className={active ? 'is-sorted' : ''}
      style={{ textAlign: right ? 'right' : 'left', cursor: 'pointer', userSelect: 'none' }}
    >
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
        {label}
        <SortIcon col={col} sortCol={sortCol} sortDir={sortDir} />
      </span>
    </th>
  );
}

export function RankPage({ today, periodFrom, periodTo, showFinancials = false, selectedStore = '' }) {
  const [search, setSearch] = useState('');
  const [sortCol, setSortCol] = useState('rank');
  const [sortDir, setSortDir] = useState('asc');
  const [filter, setFilter] = useState('todos');

  const { rows, mediaRede } = useMemo(() => {
    const entries = buildStoreMetrics(today);
    const mediaRede = Math.round(
      entries.reduce((s, e) => s + e.disponib, 0) / (entries.length || 1)
    );
    const sorted = [...entries].sort((a, b) => b.disponib - a.disponib);
    sorted.forEach((e, i) => { e.rank = i + 1; });
    return { rows: entries, mediaRede };
  }, [today]);

  const filtered = useMemo(() => {
    return rows.filter((r) => {
      if (!r.loja.toLowerCase().includes(search.toLowerCase())) return false;
      if (filter === 'critico') return r.disponib < 60;
      if (filter === 'atencao') return r.disponib >= 60 && r.disponib < 80;
      if (filter === 'ok') return r.disponib >= 80;
      if (filter === 'abaixo') return r.disponib < mediaRede;
      return true;
    });
  }, [rows, search, filter, mediaRede]);

  const sorted = useMemo(() => {
    const mult = sortDir === 'asc' ? 1 : -1;
    return [...filtered].sort((a, b) => {
      const av = a[sortCol], bv = b[sortCol];
      if (typeof av === 'number') return (av - bv) * mult;
      return String(av).localeCompare(String(bv)) * mult;
    });
  }, [filtered, sortCol, sortDir]);

  function toggleSort(col) {
    if (sortCol === col) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortCol(col);
      setSortDir(['rank', 'loja'].includes(col) ? 'asc' : 'desc');
    }
  }

  const totalRisco = rows.reduce((s, r) => s + r.risco, 0);
  const abaixoMedia = rows.filter((r) => r.disponib < mediaRede).length;
  const criticas = rows.filter((r) => r.disponib < 60).length;
  const selectedMetric = rows.find((row) => isSameStore(row.loja, selectedStore));
  const visibleRows = sorted;

  if (!today.length) {
    return (
      <Card>
        <EmptyState
          icon="upload"
          title="Nenhum dado carregado"
          description="Importe o arquivo CSV ou XLSX em Atualizar Dados para consultar o ranking de disponibilidade."
        />
      </Card>
    );
  }

  return (
    <div className="network-page">
      <PageHeader
        eyebrow="DESEMPENHO COMPARATIVO"
        title="Ranking de Franquias"
        description="Compare a disponibilidade entre unidades e acompanhe a distância em relação à média da rede."
        meta={
          <span className="ui-meta-pill">
            <Ic n="trophy" s={13} c={C.blue} />
            {periodFrom && periodTo && periodFrom !== periodTo
              ? <><strong>{formatDateBR(periodFrom)}</strong> a <strong>{formatDateBR(periodTo)}</strong></>
              : <>Dados de <strong>{periodTo ? formatDateBR(periodTo) : 'todos'}</strong></>
            }
            <span>· {rows.length} unidades</span>
          </span>
        }
      />

      <div className="rank-summary-grid">
        <Kpi label="Média da Rede" value={`${mediaRede}%`} icon="trophy" accent={C.blue} accentBg={C.blueL} />
        <Kpi label="Unidades avaliadas" value={rows.length} icon="store" accent={C.teal} accentBg={C.tealL} />
        <Kpi label="Abaixo da Média" value={abaixoMedia} icon="dn" accent={C.amber} accentBg={C.amberL} />
        <Kpi label="Críticas (<60%)" value={criticas} icon="alert" accent={C.red} accentBg={C.redL} />
        {showFinancials && <Kpi label="Receita Pausada" value={brl(totalRisco)} icon="money" accent={C.orange} accentBg={C.orangeL} small />}
      </div>

      {selectedMetric && (
        <div className="ranking-own-position">
          <span className="ranking-own-rank">#{selectedMetric.rank}</span>
          <span>
            <small>Sua posição entre {rows.length} unidades da mesma marca</small>
            <strong>{selectedMetric.loja}</strong>
          </span>
          <b>{selectedMetric.disponib}% disponível</b>
        </div>
      )}

      <Card style={{ padding: 0, overflow: 'hidden' }}>
        <div className="rank-toolbar">
          <div className="rank-search-wrap">
            <span className="rank-search-icon"><Ic n="search" s={13} c={C.muted} /></span>
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Buscar franquia..."
              aria-label="Buscar franquia"
            />
          </div>

          <div className="ui-segmented" role="group" aria-label="Filtrar por desempenho">
            {[
              ['todos', 'Todas'],
              ['ok', 'OK (≥80%)'],
              ['atencao', 'Atenção'],
              ['critico', 'Crítico'],
              ['abaixo', 'Abaixo da Média'],
            ].map(([v, l]) => (
              <button key={v} type="button" className={filter === v ? 'active' : ''} onClick={() => setFilter(v)}>
                {l}
              </button>
            ))}
          </div>

          <span className="tabular-nums" style={{ fontSize: 12, color: C.muted, marginLeft: 'auto', fontWeight: 600 }}>
            {sorted.length} de {rows.length} unidades
          </span>
        </div>

        <div className="ranking-table-scroll">
          <table className="rank-table">
            <thead>
              <tr>
                <Th col="rank" label="Posição" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} />
                <Th col="loja" label="Franquia" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} />
                <Th col="disponib" label="Disponibilidade" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} right />
                <Th col="a" label="Ativos" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} right />
                <Th col="p" label="Pausados" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} right />
                {showFinancials && <Th col="risco" label="Receita Pausada" sortCol={sortCol} sortDir={sortDir} onSort={toggleSort} right />}
                <th style={{ textAlign: 'center' }}>vs. Média da Rede</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((r) => {
                const vsRede = r.disponib - mediaRede;
                const abaixo = vsRede < 0;
                const dispColor = r.disponib >= 80 ? C.green : r.disponib >= 60 ? C.amber : C.red;
                const dispBg = r.disponib >= 80 ? C.greenL : r.disponib >= 60 ? C.amberL : C.redL;
                const isSelected = selectedMetric && isSameStore(selectedMetric.loja, r.loja);

                return (
                  <tr key={r.loja} className={isSelected ? 'ranking-row-selected' : ''}>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <span className={`rank-medal${r.rank <= 3 ? ` is-${r.rank}` : ''}`}>
                        #{r.rank}
                      </span>
                    </td>

                    <td style={{ fontWeight: 600, color: C.text, minWidth: 180 }}>
                      <span>{r.loja}</span>{' '}
                      {isSelected && <Pill color="var(--portal-accent)" bg="var(--portal-accent-soft)" s={10}>Sua unidade</Pill>}
                    </td>

                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <span className="rank-avail-cell">
                        <span className="rank-avail-bar" aria-hidden="true">
                          <span style={{ display: 'block', height: '100%', width: `${r.disponib}%`, background: dispColor, borderRadius: 99 }} />
                        </span>
                        <Pill color={dispColor} bg={dispBg} s={12}>{r.disponib}%</Pill>
                      </span>
                    </td>

                    <td style={{ textAlign: 'right', color: C.green, fontWeight: 700 }}>{r.a}</td>

                    <td style={{ textAlign: 'right', color: r.p > 0 ? C.red : C.muted, fontWeight: 700 }}>{r.p}</td>

                    {showFinancials && (
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        {r.risco > 0 ? (
                          <span style={{ color: C.orange, fontWeight: 700 }}>{brl(r.risco)}</span>
                        ) : (
                          <span style={{ color: C.muted }}>—</span>
                        )}
                      </td>
                    )}

                    <td style={{ textAlign: 'center', whiteSpace: 'nowrap' }}>
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                        <Pill color={abaixo ? C.red : C.green} bg={abaixo ? C.redL : C.greenL} s={11}>
                          {abaixo ? '▼' : '▲'} {Math.abs(vsRede)}%
                        </Pill>
                        {abaixo && <Pill color={C.red} bg={C.redL} s={10}>Abaixo</Pill>}
                      </div>
                    </td>
                  </tr>
                );
              })}

              {sorted.length === 0 && (
                <tr>
                  <td colSpan={showFinancials ? 7 : 6} style={{ textAlign: 'center', padding: '32px 20px', color: C.muted }}>
                    Nenhuma franquia encontrada com os filtros selecionados.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="rank-legend">
          <span>Média da rede: <b style={{ color: C.blue }}>{mediaRede}%</b></span>
          {[
            [C.green, '≥ 80% — OK'],
            [C.amber, '60–79% — Atenção'],
            [C.red, '< 60% — Crítico'],
          ].map(([c, l]) => (
            <span key={l} style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <span style={{ width: 8, height: 8, borderRadius: '50%', background: c, display: 'inline-block' }} />
              {l}
            </span>
          ))}
          <span style={{ marginLeft: 'auto' }}>Clique nos cabeçalhos para ordenar</span>
        </div>
      </Card>
    </div>
  );
}
