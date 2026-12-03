import { useEffect, useMemo, useState } from 'react';
import { VIEWS, categoryChoices, groupByCategory, viewCounts } from '../../utils/ifood-views.js';
import { MenuByCategory } from '../../components/ifood/MenuByCategory.jsx';
import { ScheduleConfirm, ScheduleResultCard, useScheduleEditor } from '../../components/ifood/ScheduleEditor.jsx';
import { IFoodHomologationPanel } from '../IFoodHomologationPanel.jsx';
import { CatalogPicker } from './IFoodAvailabilityPage.jsx';
import { useIFood } from './IFoodContext.js';

// Cardápio: consulta organizada por categoria (produtos, adicionais, preços, agenda). Criar e editar categorias e itens reaproveita os
// formulários travados da homologação (loja de teste, confirmação a cada operação), recolhidos aqui para não poluir a consulta.

const VIEW_FILTERS = [['all', 'Todos'], ...VIEWS.filter(([id]) => id !== 'all')];

export function IFoodMenuPage() {
  const ws = useIFood();
  const { snapshot, selected, busy, merchantId, ensureCatalog } = ws;
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [view, setView] = useState('all');
  useEffect(() => { ensureCatalog(); }, [ensureCatalog]);
  // Agenda de disponibilidade do produto (detalhes do produto): estado local desta página; o servidor aplica as travas e confere o resultado.
  const schedule = useScheduleEditor({ merchantId, catalogId: ws.catalogId, canWrite: ws.guard?.canWrite, reload: () => ws.loadCatalog(ws.catalogId, false) });

  const items = snapshot?.items || [];
  const categories = useMemo(() => categoryChoices(snapshot), [snapshot]);
  const activeCategory = categories.some((c) => c.id === category) ? category : '';
  const groups = useMemo(() => groupByCategory(items, snapshot, { category: activeCategory, query, view }), [items, snapshot, activeCategory, query, view]);
  const counts = useMemo(() => viewCounts(items, { category: activeCategory, query }), [items, activeCategory, query]);

  if (!merchantId) return <p className="ifo-muted" role="status">{ws.loadingUnits ? 'Conectando ao iFood e carregando as unidades…' : 'Selecione uma unidade para ver o cardápio.'}</p>;
  if (!snapshot) {
    return <section className="access-table-card ifo-block"><p className="ifo-muted" role="status">{busy.catalog ? 'Consultando o iFood…' : ws.errors.catalog ? 'Não foi possível ler o catálogo desta unidade.' : 'Aguardando a leitura do catálogo.'}</p>
      {!busy.catalog && ws.catalogs && <button type="button" className="ifo-primary" onClick={() => ws.loadCatalog(ws.catalogId, false)}>Tentar novamente</button>}</section>;
  }

  return (
    <>
      <section className="access-table-card ifo-block">
        <header className="access-section-heading">
          <div><h2>{selected?.name || 'Unidade'}</h2><p>{items.length} produto(s) em {categories.length} categoria(s)
            {snapshot.fetchedAt ? ` · leitura do iFood às ${new Date(snapshot.fetchedAt).toLocaleTimeString('pt-BR')}` : ''}</p></div>
          <div className="ifo-row">
            <CatalogPicker ws={ws} />
            <button type="button" className="ifo-secondary" onClick={() => ws.loadCatalog(ws.catalogId, true)} disabled={busy.catalog}>{busy.catalog ? 'Consultando…' : 'Atualizar do iFood'}</button>
          </div>
        </header>
        {snapshot.warnings?.length > 0 && <div className="av2-banner" role="status">{snapshot.warnings.join(' · ')}</div>}
        <ScheduleResultCard editor={schedule} showTechnical={ws.canSeeTechnical} />
        <div className="access-toolbar ifo-toolbar">
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Pesquisar produto ou categoria…" aria-label="Pesquisar" />
          <select className="ifo-select" value={activeCategory} onChange={(event) => setCategory(event.target.value)} aria-label="Categoria">
            <option value="">Todas as categorias</option>
            {categories.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.count})</option>)}
          </select>
          <select className="ifo-select" value={view} onChange={(event) => setView(event.target.value)} aria-label="Situação">
            {VIEW_FILTERS.map(([id, label]) => <option key={id} value={id}>{label} ({counts[id]})</option>)}
          </select>
        </div>
        <MenuByCategory groups={groups} showTechnical={ws.canSeeTechnical} schedule={schedule} />
        <ScheduleConfirm editor={schedule} merchantName={selected?.name} />
        <p className="ifo-muted">Para pausar ou reativar um produto, use a página Disponibilidade. A agenda (turnos por dia da semana) fica em «Agenda», nos detalhes de cada produto.</p>
      </section>

      {ws.status?.configured && ws.catalogs && (
        <details className="access-table-card ifo-block ifo-collapsible">
          <summary><strong>Criar e editar categorias, itens e adicionais</strong> <small className="ifo-muted">somente na loja de teste, com confirmação a cada operação</small></summary>
          <IFoodHomologationPanel embedded sections={['categorias', 'itens']} title="Criar e editar" merchantId={merchantId} merchantName={selected?.name}
            catalogs={ws.catalogs} catalogId={ws.catalogId} snapshot={snapshot} onReloadCatalog={() => ws.loadCatalog(ws.catalogId, true)} />
        </details>
      )}
    </>
  );
}
