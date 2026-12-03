import { useState } from 'react';
import { CatalogsPanel, ConnectionCards, DiagnosisBanner, DiagnosticsPanel, ItemsTable, ReasonsSummary } from '../IFoodOfficialPage.jsx';
import { GuardTab } from '../IFoodHomologationPanel.jsx';
import { useIFood } from './IFoodContext.js';

// Integrações: tudo que é técnico da conexão — credenciais, OAuth, lojas liberadas, travas de escrita, catálogos, diagnóstico da
// leitura e a visão técnica por item (UUIDs, status geral x canal, códigos de motivo). Os tokens nunca chegam ao navegador.

function TechnicalCatalogRead({ ws }) {
  const [open, setOpen] = useState(false);
  if (!ws.snapshot) return null;
  return (
    <details className="access-table-card ifo-block ifo-collapsible" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary><strong>Leitura técnica do catálogo, item por item</strong> <small className="ifo-muted">IDs, status geral x canal e códigos de motivo do iFood</small></summary>
      {open && <ItemsTable items={ws.snapshot.items || []} />}
    </details>
  );
}

export function IFoodIntegrationsPage() {
  const ws = useIFood();
  const { status, auth, merchants, selected, catalogs, catalogId, snapshot, report, busy, merchantId } = ws;
  return (
    <>
      <div className="ifo-actions">
        <button type="button" className="ifo-primary" onClick={() => ws.connect(true)} disabled={busy.connect}>{busy.connect ? 'Verificando…' : 'Testar conexão novamente'}</button>
      </div>
      <ConnectionCards status={status} auth={auth} merchants={merchants} selected={selected} />

      <section className="access-table-card ifo-block">
        <header className="access-section-heading"><div><h2>Travas de segurança das escritas</h2><p>Conferidas no servidor a cada operação; aqui só a situação atual.</p></div></header>
        <GuardTab guard={ws.guard} error={ws.guardError} onRefresh={ws.loadGuard} showScript={false} />
      </section>

      {merchantId && (
        <>
          <CatalogsPanel catalogs={catalogs} selectedId={catalogId} onSelect={(id) => ws.loadCatalog(id, false)} />
          <div className="ifo-actions">
            <button type="button" className="ifo-secondary" onClick={() => ws.loadCatalog(catalogId, false)} disabled={busy.catalog || !catalogs}>{busy.catalog ? 'Consultando o iFood…' : snapshot ? 'Recarregar catálogo' : 'Carregar catálogo'}</button>
            {snapshot && <button type="button" className="ifo-link" onClick={() => ws.loadCatalog(catalogId, true)} disabled={busy.catalog}>Ignorar cache (nova consulta)</button>}
            <button type="button" className="ifo-secondary" onClick={ws.diagnose} disabled={busy.diagnose || !catalogs}>{busy.diagnose ? 'Diagnosticando…' : 'Diagnosticar leitura do catálogo'}</button>
            {snapshot?.cached && <small className="ifo-muted">Resultado em cache de poucos segundos.</small>}
          </div>
          <DiagnosisBanner diagnosis={snapshot?.diagnosis} />
          <DiagnosticsPanel report={report} />
          {snapshot && <ReasonsSummary snapshot={snapshot} />}
          <TechnicalCatalogRead ws={ws} />
        </>
      )}
    </>
  );
}
