import { useState, useMemo } from 'react';
import { C } from '../constants.js';
import { Card } from '../components/ui/Card.jsx';
import { Kpi } from '../components/ui/Kpi.jsx';
import { Pill } from '../components/ui/Pill.jsx';
import { Ic } from '../components/ui/Icon.jsx';
import { EmptyState } from '../components/ui/EmptyState.jsx';
import { PageHeader } from '../components/ui/PageHeader.jsx';
import { HBar } from '../components/ui/charts/HBar.jsx';
import { Donut } from '../components/ui/charts/Donut.jsx';
import { AlertIgnoreForm } from '../components/ui/AlertIgnoreForm.jsx';
import { pct, brl, shortName } from '../utils/format.js';
import { buildAlertCatalogOptions, isAlertIgnored } from '../utils/alert-ignores.js';

const CAT_FILTERS = [
  ['all', 'Todas'],
  ['most-paused', 'Mais pausados'],
  ['zero-active', 'Sem nenhum ativo'],
  ['zero-paused', '100% ativo'],
];

export function CatPage({
  today, showFinancials = false, canManageIgnores = false,
  alertIgnores = [], ignoresLoading = false, ignoresError = null, onCreateIgnore,
}) {
  const [sel, setSel] = useState(null);
  const [query, setQuery] = useState('');
  const [catFilter, setCatFilter] = useState('all');
  const [showIgnored, setShowIgnored] = useState(false);
  const [ignoringCat, setIgnoringCat] = useState(null);

  const catalogOptions = useMemo(() => buildAlertCatalogOptions(today), [today]);
  const effectiveIgnores = showIgnored ? [] : alertIgnores;

  const cats = useMemo(() => {
    const map = {};
    today.forEach((r) => {
      if (isAlertIgnored({ type: 'category', target: r.categoria, loja: r.loja }, effectiveIgnores)) return;
      if (!map[r.categoria])
        map[r.categoria] = {
          cat: r.categoria,
          t: 0,
          p: 0,
          a: 0,
          itens: [],
          risco: 0,
        };
      const m = map[r.categoria];
      m.t++;
      if (r.status === 'Pausado') {
        m.p++;
        m.risco += r.precoNum;
        m.itens.push(r);
      } else m.a++;
    });
    return Object.values(map)
      .map((m) => ({ ...m, score: pct(m.a, m.t) }))
      .sort((a, b) => b.p - a.p);
  }, [today, effectiveIgnores]);

  const ignoredCategoryNames = useMemo(() => {
    const set = new Set();
    today.forEach((r) => {
      if (r.categoria && isAlertIgnored({ type: 'category', target: r.categoria, loja: r.loja }, alertIgnores)) {
        set.add(r.categoria);
      }
    });
    return set;
  }, [today, alertIgnores]);

  const visibleCats = useMemo(() => {
    const term = query.trim().toLocaleLowerCase('pt-BR');
    let list = cats.filter((c) => !term || String(c.cat || '').toLocaleLowerCase('pt-BR').includes(term));
    if (catFilter === 'zero-active') list = list.filter((c) => c.a === 0 && c.t > 0);
    if (catFilter === 'zero-paused') list = list.filter((c) => c.p === 0 && c.t > 0);
    if (catFilter === 'most-paused') list = [...list].sort((a, b) => b.p - a.p);
    return list;
  }, [cats, query, catFilter]);

  if (!today.length) {
    return (
      <Card>
        <EmptyState
          icon="upload"
          title="Nenhum dado carregado"
          description="Vá para Atualizar Dados e importe seu arquivo CSV ou XLSX para visualizar a disponibilidade por categoria."
        />
      </Card>
    );
  }

  return (
    <div className="network-page">
      <PageHeader
        eyebrow="MONITORAMENTO POR CATEGORIA"
        title="Categorias"
        description="Identifique categorias com maior volume de itens pausados e menor disponibilidade no cardápio."
      />

      <div className="network-kpis">
        <Kpi
          label="Total de Categorias"
          value={cats.length}
          icon="cat"
          accent={C.blue}
          accentBg={C.blueL}
        />
        <Kpi
          label="Categoria mais afetada"
          value={cats[0]?.cat.split(' ').slice(0, 2).join(' ') || '—'}
          icon="fire"
          accent={C.red}
          accentBg={C.redL}
          sub={`${cats[0]?.p || 0} itens pausados`}
          small
        />
        <Kpi
          label="Categorias com maioria pausada"
          value={cats.filter((c) => pct(c.p, c.t) > 50).length}
          icon="alert"
          accent={C.red}
          accentBg={C.redL}
          sub="mais de 50% dos itens pausados"
        />
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(300px,1fr))', gap: 16 }}>
        <Card>
          <div className="ui-card-header">
            <div>
              <h2 className="ui-card-title">Itens pausados por categoria</h2>
              <p className="ui-card-subtitle">Top 8 categorias com maior volume pausado</p>
            </div>
          </div>
          <HBar
            data={cats.slice(0, 8).map((c) => ({ n: c.cat, v: c.p }))}
            maxItems={8}
            color={(d) => {
              const c = cats.find((x) => x.cat === d.n);
              return c && pct(c.p, c.t) > 50 ? C.red : C.amber;
            }}
          />
        </Card>

        <Card>
          <div className="ui-card-header">
            <div>
              <h2 className="ui-card-title">Distribuição entre categorias</h2>
              <p className="ui-card-subtitle">Participação sobre o total de itens pausados</p>
            </div>
          </div>
          <Donut data={cats.slice(0, 7).map((c) => ({ n: c.cat, v: c.p }))} />
        </Card>
      </div>

      <Card>
        <div className="ui-card-header">
          <div>
            <h2 className="ui-card-title">Detalhes por Categoria</h2>
            <p className="ui-card-subtitle">Clique em uma categoria para inspecionar os produtos pausados</p>
          </div>
          <span className="ui-meta-pill">{visibleCats.length} de {cats.length} categorias</span>
        </div>

        <div className="category-guide">
          <span><b>Pausados</b> itens indisponíveis agora</span>
          <span><b>Ativos</b> itens disponíveis agora</span>
          <span><b>Disponibilidade</b> percentual ativo da categoria</span>
        </div>

        <div className="category-toolbar">
          <input
            type="search"
            value={query}
            placeholder="Pesquisar categoria..."
            aria-label="Pesquisar categoria"
            onChange={(event) => setQuery(event.target.value)}
          />
          <div className="items-status-chips">
            {CAT_FILTERS.map(([value, label]) => (
              <button type="button" key={value} className={catFilter === value ? 'active' : ''} onClick={() => setCatFilter(value)}>{label}</button>
            ))}
          </div>
          <label className="draft-price-toggle">
            <input type="checkbox" checked={showIgnored} onChange={(event) => setShowIgnored(event.target.checked)} />
            Mostrar ignoradas
          </label>
        </div>

        {ignoresError && (
          <div className="ui-alert ui-alert-danger" style={{ marginBottom: 12 }}>
            Não foi possível carregar as exclusões cadastradas — categorias que deveriam estar ocultas podem estar aparecendo.
          </div>
        )}

        <div className="cat-list">
          {visibleCats.map((c) => {
            const on = sel?.cat === c.cat;
            const sc = c.score;
            const scColor = sc >= 80 ? C.green : sc >= 60 ? C.amber : C.red;
            const scBg = sc >= 80 ? C.greenL : sc >= 60 ? C.amberL : C.redL;
            const isCritical = pct(c.p, c.t) > 50;
            return (
              <div key={c.cat}>
                <div
                  role="button"
                  tabIndex={0}
                  aria-expanded={on}
                  onClick={() => setSel(on ? null : c)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSel(on ? null : c); } }}
                  className={`cat-row-header${on ? ' is-open' : ''}${isCritical ? ' is-critical' : ''}`}
                >
                  <div className="cat-row-title">
                    <Ic n={on ? 'chevronDown' : 'expand'} s={14} c={on ? 'var(--portal-accent)' : C.muted} />
                    <Ic n="cat" s={14} c={on ? 'var(--portal-accent)' : C.muted} />
                    <span>{c.cat}</span>
                    {isCritical && <Pill color={C.red} bg={C.redL} s={10}>Crítica</Pill>}
                  </div>

                  <div className="cat-row-bar" title={`${sc}% disponível`}>
                    <div className="ui-bar-track">
                      <div className="ui-bar-fill" style={{ width: `${sc}%`, background: scColor }} />
                    </div>
                  </div>

                  <div className="cat-row-meta">
                    {showFinancials && c.risco > 0 && (
                      <Pill color={C.orange} bg={C.orangeL} s={11}>
                        {brl(c.risco)}
                      </Pill>
                    )}
                    <span className="category-counts" style={{ color: C.muted }}>
                      <b style={{ color: c.p > 0 ? C.red : C.muted }}>{c.p}</b> pausados · <b style={{ color: C.green }}>{c.a}</b> ativos · {c.t} total
                    </span>
                    <Pill color={scColor} bg={scBg} s={11}>
                      {sc}% ativos
                    </Pill>
                    {ignoredCategoryNames.has(c.cat) && (
                      <Pill color={C.purple} bg={C.purpleL} s={10}>Ignorada</Pill>
                    )}
                    {canManageIgnores && !ignoredCategoryNames.has(c.cat) && (
                      <button
                        type="button"
                        className="ui-btn ui-btn-ghost ui-btn-sm"
                        onClick={(event) => { event.stopPropagation(); setIgnoringCat(ignoringCat === c.cat ? null : c.cat); }}
                        style={{ color: C.blue }}
                      >
                        {ignoringCat === c.cat ? 'Cancelar' : 'Ignorar'}
                      </button>
                    )}
                  </div>
                </div>

                {ignoringCat === c.cat && (
                  <div style={{ marginTop: 6 }}>
                    <AlertIgnoreForm
                      compact
                      fixedType="category"
                      fixedTarget={c.cat}
                      catalogOptions={catalogOptions}
                      onCreate={onCreateIgnore}
                      onDone={() => setIgnoringCat(null)}
                    />
                  </div>
                )}

                {on && (
                  <div className="cat-row-drawer">
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
                      <div className="ui-bar-track" style={{ flex: 1, height: 8 }}>
                        <div className="ui-bar-fill" style={{ width: `${pct(c.p, c.t)}%`, background: C.red }} />
                      </div>
                      <span className="tabular-nums" style={{ fontSize: 12, fontWeight: 700, color: C.red }}>
                        {pct(c.p, c.t)}% pausado ({c.p} de {c.t})
                      </span>
                    </div>
                    <div className="cat-drawer-items">
                      {c.itens
                        .sort((a, b) => b.precoNum - a.precoNum)
                        .map((r, i) => (
                          <div key={i} className="cat-drawer-item">
                            <Ic n="pause" s={11} c={C.red} />
                            <div style={{ flex: 1, fontSize: 12.5, fontWeight: 500, color: C.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                              {r.item}
                            </div>
                            <div style={{ fontSize: 11.5, color: C.muted, flexShrink: 0 }}>
                              {shortName(r.loja) || r.loja}
                            </div>
                            {showFinancials && r.precoNum > 0 && (
                              <div className="tabular-nums" style={{ fontSize: 12, fontWeight: 700, color: C.orange, flexShrink: 0 }}>
                                {brl(r.precoNum)}
                              </div>
                            )}
                          </div>
                        ))}
                      {!c.itens.length && (
                        <div style={{ fontSize: 12, color: C.muted, padding: '8px 4px' }}>
                          Nenhum item pausado nesta categoria.
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
          {!visibleCats.length && <div className="empty-state">Nenhuma categoria encontrada neste filtro.</div>}
        </div>
      </Card>
    </div>
  );
}
