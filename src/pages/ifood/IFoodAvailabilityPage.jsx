import { useEffect, useMemo, useState } from 'react';
import { AVAILABILITY } from '../../utils/ifood-official.js';
import { KIND_CHOICES, VIEWS, catalogLabel, categoryChoices, listItems, reasonChoices, viewCounts } from '../../utils/ifood-views.js';
import { ActionConfirm, ActionResultCard } from '../../components/ifood/AvailabilityActions.jsx';
import { AvailabilityTable } from '../../components/ifood/AvailabilityTable.jsx';
import { useIFood } from './IFoodContext.js';

// Disponibilidade: o operador filtra, vê o motivo e pausa/reativa na própria linha. Depois de cada operação o portal relê o iFood e
// esta listagem e os números abaixo vêm do mesmo resultado (mesma regra de classificação, sem consulta paralela).

export function CatalogPicker({ ws }) {
  if (!ws.catalogs || ws.catalogs.length < 2) return null;
  return (
    <label className="ifo-inline">Catálogo
      <select className="ifo-select" value={ws.catalogId} onChange={(event) => ws.loadCatalog(event.target.value, false)} aria-label="Catálogo">
        {ws.catalogs.map((c) => <option key={c.catalogId} value={c.catalogId}>{catalogLabel(c)}</option>)}
      </select>
    </label>
  );
}

export function IFoodAvailabilityPage() {
  const ws = useIFood();
  const { snapshot, actions, scope, setScope, guard, selected, busy, merchantId, ensureCatalog } = ws;
  const [view, setView] = useState('unavailable');
  const [category, setCategory] = useState('');
  const [kind, setKind] = useState('');
  const [reason, setReason] = useState('');
  const [addons, setAddons] = useState('');
  const [query, setQuery] = useState('');
  useEffect(() => { ensureCatalog(); }, [ensureCatalog]);

  const items = snapshot?.items || [];
  const categories = useMemo(() => categoryChoices(snapshot), [snapshot]);
  const activeCategory = categories.some((c) => c.id === category) ? category : '';
  const recorte = { category: activeCategory, query };
  const counts = useMemo(() => viewCounts(items, recorte), [items, activeCategory, query]); // eslint-disable-line react-hooks/exhaustive-deps
  const reasons = useMemo(() => reasonChoices(items, recorte), [items, activeCategory, query]); // eslint-disable-line react-hooks/exhaustive-deps
  const visible = useMemo(() => listItems(items, { view, category: activeCategory, kind: view === 'available' ? '' : kind, reason: view === 'available' ? '' : reason, query, options: addons }),
    [items, view, activeCategory, kind, reason, query, addons]);

  if (!merchantId) return <p className="ifo-muted" role="status">{ws.loadingUnits ? 'Conectando ao iFood e carregando as unidades…' : 'Selecione uma unidade para ver a disponibilidade.'}</p>;
  if (!snapshot) {
    // O motivo detalhado do erro já aparece no aviso vermelho do topo; aqui só o estado e a saída (sem repetir a mensagem).
    return <section className="access-table-card ifo-block"><p className="ifo-muted" role="status">{busy.catalog ? 'Consultando o iFood…' : ws.errors.catalog ? 'Não foi possível ler o catálogo desta unidade.' : 'Aguardando a leitura do catálogo.'}</p>
      {!busy.catalog && ws.catalogs && <button type="button" className="ifo-primary" onClick={() => ws.loadCatalog(ws.catalogId, false)}>Tentar novamente</button>}</section>;
  }

  return (
    <>
      <section className="access-table-card ifo-block">
        <header className="access-section-heading">
          <div><h2>{selected?.name || 'Unidade'}</h2><p>{items.length} produto(s) em {snapshot.summary?.categories ?? categories.length} categoria(s)
            {snapshot.fetchedAt ? ` · leitura do iFood às ${new Date(snapshot.fetchedAt).toLocaleTimeString('pt-BR')}` : ''}</p></div>
          <div className="ifo-row">
            <CatalogPicker ws={ws} />
            <button type="button" className="ifo-secondary" onClick={() => ws.loadCatalog(ws.catalogId, true)} disabled={busy.catalog}>{busy.catalog ? 'Consultando…' : 'Atualizar do iFood'}</button>
          </div>
        </header>
        {snapshot.warnings?.length > 0 && <div className="av2-banner" role="status">{snapshot.warnings.join(' · ')}</div>}
        {guard && !guard.canWrite && <p className="ifo-muted">Pausar e reativar estão bloqueados neste ambiente: {guard.blockers?.[0] || 'escritas não liberadas'}</p>}

        <div className="ifo-kpi-strip" aria-label="Resumo da disponibilidade">
          <div className="ifo-kpi-tile"><span>Total de produtos</span><strong>{counts.all}</strong></div>
          <div className="ifo-kpi-tile is-ok"><span>Disponíveis</span><strong>{counts.available}</strong></div>
          <div className="ifo-kpi-tile is-danger"><span>Indisponíveis</span><strong>{counts.unavailable}</strong></div>
          {counts.optionsDown > 0 && (
            <div className="ifo-kpi-tile is-warn"><span>Com adicional indisponível</span><strong>{counts.optionsDown}</strong></div>
          )}
          {counts.byKind.unknown > 0 && (
            <div className="ifo-kpi-tile is-neutral"><span>Não verificados</span><strong>{counts.byKind.unknown}</strong></div>
          )}
        </div>

        <div className="av2-tabs ifo-filters" role="tablist" aria-label="Situação dos produtos">
          {VIEWS.map(([id, label]) => (
            <button key={id} type="button" role="tab" aria-selected={view === id} className={view === id ? 'active' : ''} onClick={() => { setView(id); setKind(''); setReason(''); }}>
              {label} ({counts[id]})
            </button>
          ))}
        </div>

        <div className="access-toolbar ifo-toolbar">
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Pesquisar produto ou categoria…" aria-label="Pesquisar" />
          <select className="ifo-select" value={activeCategory} onChange={(event) => setCategory(event.target.value)} aria-label="Categoria">
            <option value="">Todas as categorias</option>
            {categories.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.count})</option>)}
          </select>
          {view !== 'available' && (
            <>
              <select className="ifo-select" value={kind} onChange={(event) => setKind(event.target.value)} aria-label="Tipo de indisponibilidade">
                <option value="">Todos os tipos</option>
                {KIND_CHOICES.map((k) => <option key={k} value={k}>{AVAILABILITY[k].label} ({counts.byKind[k] || 0})</option>)}
              </select>
              <select className="ifo-select" value={reason} onChange={(event) => setReason(event.target.value)} aria-label="Motivo">
                <option value="">Todos os motivos</option>
                {reasons.map((r) => <option key={r.code} value={r.code}>{r.label} ({r.count})</option>)}
              </select>
            </>
          )}
          <select className="ifo-select" value={addons} onChange={(event) => setAddons(event.target.value)} aria-label="Adicionais">
            <option value="">Adicionais: todos os produtos</option>
            <option value="unavailable">Só com adicional indisponível ({counts.optionsDown})</option>
          </select>
        </div>
        <p className="ifo-muted" role="status">{visible.length} produto(s) na lista{addons ? ' (com adicional indisponível: abra “grupos de adicionais” para reativar)' : ''}.</p>

        <ActionResultCard actions={actions} showTechnical={ws.canSeeTechnical} />
        <AvailabilityTable items={visible} actions={actions} scope={scope} unitName={selected?.name} showTechnical={ws.canSeeTechnical} openOptions={Boolean(addons)} />
        <ActionConfirm actions={actions} merchantName={selected?.name} snapshot={snapshot} scope={scope} onScope={setScope} />
      </section>
    </>
  );
}
