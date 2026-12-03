import { useState, useMemo } from 'react';
import { C } from '../constants.js';
import { Card } from '../components/ui/Card.jsx';
import { Ic } from '../components/ui/Icon.jsx';
import { Ring } from '../components/ui/charts/Ring.jsx';
import { Pill } from '../components/ui/Pill.jsx';
import { EmptyState } from '../components/ui/EmptyState.jsx';
import { PageHeader } from '../components/ui/PageHeader.jsx';
import { brl } from '../utils/format.js';
import { buildStoreMetrics } from '../utils/analytics.js';

export function FranchPage({ today, detailRows = today }) {
  const [search, setSearch] = useState('');
  const [sel, setSel] = useState(null);
  const [itemTab, setItemTab] = useState('pausados');
  const [filter, setFilter] = useState('todos');

  const lojas = useMemo(() => {
    const baseMetrics = buildStoreMetrics(today);
    const allScores = baseMetrics.map((store) => store.disponib);
    const mediaRede = Math.round(
      allScores.reduce((s, x) => s + x, 0) / (allScores.length || 1)
    );
    return baseMetrics
      .map((m) => {
        const score = m.disponib;
        const rank = baseMetrics.filter((x) => x.disponib < score).length + 1;
        return {
          ...m,
          cats: m.cats,
          score,
          rank,
          total: baseMetrics.length,
          mediaRede,
          vsRede: score - mediaRede,
        };
      })
      .sort((a, b) => a.score - b.score);
  }, [today]);

  const filtered = useMemo(
    () =>
      lojas.filter((l) => {
        if (!l.loja.toLowerCase().includes(search.toLowerCase())) return false;
        if (filter === 'critico') return l.score < 60;
        if (filter === 'atencao') return l.score >= 60 && l.score < 80;
        if (filter === 'ok') return l.score >= 80;
        return true;
      }),
    [lojas, search, filter]
  );

  const selItems = sel ? detailRows.filter((r) => r.loja === sel.loja) : [];
  const selPausados = selItems.filter((r) => r.status === 'Pausado').sort((a, b) => b.precoNum - a.precoNum);
  const selAtivos = selItems.filter((r) => r.status === 'Ativo').sort((a, b) => b.precoNum - a.precoNum);

  const catBreak = useMemo(() => {
    if (!sel) return [];
    const map = {};
    selPausados.forEach((r) => {
      if (!map[r.categoria]) map[r.categoria] = { n: r.categoria, p: 0, risco: 0 };
      map[r.categoria].p++;
      map[r.categoria].risco += r.precoNum;
    });
    return Object.values(map).sort((a, b) => b.p - a.p);
  }, [sel, selPausados]);

  if (!today.length) {
    return (
      <Card>
        <EmptyState
          icon="upload"
          title="Nenhum dado carregado"
          description="Importe seu arquivo CSV ou XLSX em Atualizar Dados para explorar as franquias da rede."
        />
      </Card>
    );
  }

  return (
    <div className="network-page">
      <PageHeader
        eyebrow="ANÁLISE POR UNIDADE"
        title="Franquias"
        description="Selecione uma unidade para inspecionar disponibilidade, categorias impactadas e itens pausados."
        meta={<span className="ui-meta-pill">{filtered.length} de {lojas.length} unidades</span>}
      />

      <div className="franch-layout">
        <div className="franch-sidebar">
          <div className="rank-search-wrap">
            <span className="rank-search-icon"><Ic n="search" s={13} c={C.muted} /></span>
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Buscar franquia..."
              aria-label="Buscar franquia"
            />
          </div>

          <div className="ui-segmented" role="group" aria-label="Filtrar unidades" style={{ width: '100%' }}>
            {[
              ['todos', 'Todas'],
              ['critico', 'Crítico'],
              ['atencao', 'Atenção'],
              ['ok', 'OK'],
            ].map(([v, l]) => (
              <button key={v} type="button" style={{ flex: 1 }} className={filter === v ? 'active' : ''} onClick={() => setFilter(v)}>
                {l}
              </button>
            ))}
          </div>

          <div className="franch-counts">
            {[
              [lojas.filter((l) => l.score < 60).length, 'Críticas', C.red, C.redL, 'critico'],
              [lojas.filter((l) => l.score >= 60 && l.score < 80).length, 'Atenção', C.amber, C.amberL, 'atencao'],
              [lojas.filter((l) => l.score >= 80).length, 'OK', C.green, C.greenL, 'ok'],
            ].map(([v, l, c, bg, f]) => (
              <button
                key={l}
                type="button"
                className="franch-count-btn"
                onClick={() => setFilter(filter === f ? 'todos' : f)}
                style={{ background: bg, borderColor: filter === f ? c : 'transparent' }}
              >
                <strong style={{ color: c }}>{v}</strong>
                <span>{l}</span>
              </button>
            ))}
          </div>

          <div className="franch-list">
            {filtered.map((l) => {
              const on = sel?.loja === l.loja;
              const sc = l.score;
              return (
                <button
                  key={l.loja}
                  type="button"
                  onClick={() => {
                    setSel(on ? null : l);
                    setItemTab('pausados');
                  }}
                  className={`franch-card${on ? ' is-selected' : ''}`}
                >
                  <Ring v={sc} size={44} />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontWeight: 650, fontSize: 13, color: C.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {l.loja}
                    </div>
                    <div className="tabular-nums" style={{ fontSize: 11.5, color: C.muted, marginTop: 2 }}>
                      <span style={{ color: C.green, fontWeight: 600 }}>{l.a} ativos</span>
                      {' · '}
                      <span style={{ color: C.red, fontWeight: 600 }}>{l.p} pausados</span>
                    </div>
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 3, flexShrink: 0 }}>
                    {l.risco > 0 && <Pill color={C.orange} bg={C.orangeL} s={10}>{brl(l.risco)}</Pill>}
                    <div className="tabular-nums" style={{ fontSize: 11, fontWeight: 600, color: l.vsRede >= 0 ? C.green : C.red }}>
                      {l.vsRede >= 0 ? '▲' : '▼'} {Math.abs(l.vsRede)}% vs rede
                    </div>
                  </div>
                </button>
              );
            })}
            {filtered.length === 0 && (
              <div className="empty-state" style={{ padding: 24 }}>Nenhuma franquia encontrada</div>
            )}
          </div>
        </div>

        {sel ? (
          <div className="franch-detail">
            <Card>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 12 }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 16, color: C.text }}>{sel.loja}</div>
                  <div style={{ fontSize: 12, color: C.muted, marginTop: 2 }}>
                    {sel.t} itens no cardápio no período
                  </div>
                </div>
                <button type="button" className="ui-btn ui-btn-ghost ui-btn-sm" onClick={() => setSel(null)} aria-label="Fechar detalhes">
                  <Ic n="close" s={16} c={C.muted} />
                </button>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(115px,1fr))', gap: 8, marginBottom: 12 }}>
                {[
                  [
                    'Disponibilidade',
                    `${sel.score}%`,
                    sel.score >= 80 ? C.green : sel.score >= 60 ? C.amber : C.red,
                    sel.score >= 80 ? C.greenL : sel.score >= 60 ? C.amberL : C.redL,
                  ],
                  ['Ativos', sel.a, C.green, C.greenL],
                  ['Pausados', sel.p, C.red, C.redL],
                  ['Receita Pausada', brl(sel.risco), C.orange, C.orangeL],
                ].map(([l, v, c, bg]) => (
                  <div key={l} className="tabular-nums" style={{ background: bg, borderRadius: 8, padding: '10px 12px' }}>
                    <div style={{ fontSize: String(v).length > 8 ? 14 : 20, fontWeight: 700, color: c }}>{v}</div>
                    <div style={{ fontSize: 11, color: C.muted, marginTop: 2 }}>{l}</div>
                  </div>
                ))}
              </div>

              <div className={`ui-alert ${sel.vsRede >= 0 ? 'ui-alert-ok' : 'ui-alert-danger'}`}>
                <Ic n={sel.vsRede >= 0 ? 'trophy' : 'alert'} s={15} c="currentColor" />
                <span>
                  <b>{sel.vsRede >= 0 ? `${sel.vsRede}% acima` : `${Math.abs(sel.vsRede)}% abaixo`}</b>{' '}
                  da média da rede ({sel.mediaRede}%) · Ranking: <b>#{sel.total - sel.rank + 1}</b> de {sel.total}
                </span>
              </div>
            </Card>

            {catBreak.length > 0 && (
              <Card>
                <div className="ui-card-header">
                  <h2 className="ui-card-title">Pausados por Categoria</h2>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {catBreak.map((c, i) => (
                    <div
                      key={i}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        padding: '8px 11px',
                        background: 'var(--bg-subtle)',
                        border: '1px solid var(--border-subtle)',
                        borderRadius: 8,
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0 }}>
                        <Ic n="cat" s={13} c={C.muted} />
                        <span style={{ fontSize: 12.5, fontWeight: 600, color: C.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {c.n}
                        </span>
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
                        <Pill color={C.red} bg={C.redL} s={11}>{c.p} pausados</Pill>
                        {c.risco > 0 && <Pill color={C.orange} bg={C.orangeL} s={11}>{brl(c.risco)}</Pill>}
                      </div>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            <Card>
              <div className="franch-tabs" role="tablist">
                {[
                  ['pausados', `Pausados (${selPausados.length})`, C.red],
                  ['ativos', `Ativos (${sel?.a || 0})`, C.green],
                ].map(([v, l, c]) => (
                  <button
                    key={v}
                    type="button"
                    role="tab"
                    aria-selected={itemTab === v}
                    className={itemTab === v ? 'active' : ''}
                    style={itemTab === v ? { color: c } : undefined}
                    onClick={() => setItemTab(v)}
                  >
                    {l}
                  </button>
                ))}
              </div>

              {itemTab === 'pausados' && sel.risco > 0 && (
                <div className="ui-alert ui-alert-warn" style={{ marginBottom: 10 }}>
                  <Ic n="money" s={14} c="currentColor" />
                  <span>Receita travada estimada: <b>{brl(sel.risco)}</b></span>
                </div>
              )}

              <div style={{ maxHeight: 360, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 5 }}>
                {(itemTab === 'pausados' ? selPausados : selAtivos).map((r, i) => (
                  <div key={i} className="cat-drawer-item">
                    <Ic n={itemTab === 'pausados' ? 'pause' : 'check'} s={12} c={itemTab === 'pausados' ? C.red : C.green} />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 12.5, fontWeight: 600, color: C.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {r.item}
                      </div>
                      <div style={{ fontSize: 11, color: C.muted }}>{r.categoria}</div>
                    </div>
                    {r.precoNum > 0 && (
                      <div className="tabular-nums" style={{ fontSize: 12, fontWeight: 700, color: itemTab === 'pausados' ? C.orange : C.green, flexShrink: 0 }}>
                        {brl(r.precoNum)}
                      </div>
                    )}
                  </div>
                ))}
                {(itemTab === 'pausados' ? selPausados : selAtivos).length === 0 && (
                  <div className="empty-state" style={{ padding: 24 }}>
                    {itemTab === 'pausados'
                      ? 'Nenhum item pausado nesta unidade.'
                      : `${sel?.a || 0} itens ativos. O XLSX traz o total, mas não a lista nominal dos ativos.`}
                  </div>
                )}
              </div>
            </Card>
          </div>
        ) : (
          <Card>
            <EmptyState
              icon="store"
              title="Selecione uma franquia"
              description="Escolha uma unidade na lista ao lado para visualizar disponibilidade, categorias impactadas, itens pausados e receita em risco."
            />
          </Card>
        )}
      </div>
    </div>
  );
}
