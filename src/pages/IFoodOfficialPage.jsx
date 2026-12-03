import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AVAILABILITY, AVAILABILITY_ORDER, DIAGNOSIS, SCOPE_LABEL, countByAvailability, describeError, filterItems, formatDuration,
  formatPrice, ifoodApi, optionState, reasonsSourceLabel, statusLine, summarizeReasons,
} from '../utils/ifood-official.js';
import { IFoodHomologationPanel } from './IFoodHomologationPanel.jsx';
import { ActionConfirm, ActionResultCard, RowAction, useAvailabilityActions } from '../components/ifood/AvailabilityActions.jsx';
import { canActOnOption, targetFromItem, targetFromOption } from '../utils/ifood-availability.js';
import { homologationApi } from '../utils/ifood-homologation.js';

const MODE_LABEL = { read_only: 'somente leitura', homologation: 'homologação (escrita só na loja de teste)' };

const KIND_FILTERS = [
  ['unavailable', 'Indisponíveis e não verificados'], ['manual_pause', AVAILABILITY.manual_pause.label], ['temporary', AVAILABILITY.temporary.label],
  ['restriction', AVAILABILITY.restriction.label], ['unexplained', AVAILABILITY.unexplained.label], ['unknown', AVAILABILITY.unknown.label],
  ['available', 'Disponíveis'], ['all', 'Todos'],
];

export function KindBadge({ kind }) {
  const meta = AVAILABILITY[kind] || { label: kind, tone: 'restriction' };
  return <span className={`ifo-badge ifo-${meta.tone}`} title={meta.hint}>{meta.label}</span>;
}

function Status({ tone, children }) {
  return <span className={`ifo-dot ifo-dot-${tone}`}><i aria-hidden="true" />{children}</span>;
}

export function ConnectionCards({ status, auth, merchants, selected }) {
  const configured = status?.configured;
  return (
    <div className="access-kpis ifo-cards">
      <article>
        <small>Conexão com a API oficial</small>
        {!status ? <strong className="access-date">Verificando…</strong>
          : <strong className="access-date"><Status tone={configured ? 'ok' : 'bad'}>{configured ? 'Credenciais configuradas' : 'Credenciais ausentes'}</Status></strong>}
        <small>{status ? `Servidor: ${status.baseHost || '—'} · modo ${MODE_LABEL[status.mode] || status.mode}` : ' '}</small>
      </article>
      <article>
        <small>Autenticação (OAuth2)</small>
        {!auth ? <strong className="access-date">{configured === false ? 'Não testada' : 'Aguardando…'}</strong>
          : auth.ok ? <strong className="access-date"><Status tone="ok">Autenticado</Status></strong>
            : <strong className="access-date"><Status tone="bad">Falhou</Status></strong>}
        <small>{auth?.ok ? `Token válido por ${formatDuration(auth.expiresIn)} (nunca exibido)` : auth?.message || 'O token fica só no servidor.'}</small>
      </article>
      <article>
        <small>Loja de teste autorizada</small>
        <strong className="access-date">{selected ? selected.name : merchants ? (merchants.length ? 'Selecione uma loja' : 'Nenhuma loja autorizada') : '—'}</strong>
        <small>{status?.restrictedToAllowlist ? `Consulta restrita a ${status.allowedMerchants} loja(s) liberada(s)` : 'Sem lista de lojas liberadas (qualquer loja autorizada ao app)'}</small>
      </article>
      <article>
        <small>Operações de escrita</small>
        {status?.writesEnabled
          ? <strong className="access-date"><Status tone="warn">Homologação (loja de teste)</Status></strong>
          : <strong className="access-date"><Status tone="ok">Desabilitadas</Status></strong>}
        <small>{status?.writesEnabled ? 'Só na loja de teste, com confirmação a cada operação; bloqueadas em produção' : 'Nenhuma escrita é possível neste ambiente'}</small>
      </article>
    </div>
  );
}

export function MerchantPanel({ overview }) {
  if (!overview) return null;
  const reasons = overview.storeReasons || [];
  const state = Array.isArray(overview.status) ? overview.status : overview.status ? [overview.status] : [];
  return (
    <section className="access-table-card ifo-block">
      <header className="access-section-heading"><div><h2>Situação da loja</h2><p>{overview.details?.name || overview.merchantId}</p></div></header>
      {reasons.length ? (
        <ul className="ifo-reasons">{reasons.map((r, i) => (
          <li key={i}><KindBadge kind={r.kind} /> <strong>{r.label}</strong>{r.start || r.end ? <small> {r.start || '—'} → {r.end || '—'}</small> : null}{r.description ? <small> · {r.description}</small> : null}</li>
        ))}</ul>
      ) : <p className="ifo-muted">Nenhuma interrupção programada ou ativa retornada pelo iFood.</p>}
      {state.length > 0 && <p className="ifo-muted">Estado reportado: {state.map((s) => [s.operation, s.state?.state || s.state].filter(Boolean).join(' ')).filter(Boolean).join(' · ') || '—'}</p>}
      {overview.warnings?.length > 0 && <p className="ifo-muted">Avisos: {overview.warnings.join('; ')}</p>}
    </section>
  );
}

export function CatalogsPanel({ catalogs, selectedId, onSelect }) {
  if (!catalogs) return null;
  return (
    <section className="access-table-card ifo-block">
      <header className="access-section-heading"><div><h2>Catálogos disponíveis</h2><p>{catalogs.length} catálogo(s) retornado(s) pelo iFood</p></div></header>
      <div className="access-table-wrap"><table className="access-table">
        <thead><tr><th>Catálogo</th><th>Canal</th><th>Status</th><th /></tr></thead>
        <tbody>{catalogs.map((c) => {
          const ctx = [].concat(c.context || c.catalogContext || []).join(', ') || '—';
          return (
            <tr key={c.catalogId} className={c.catalogId === selectedId ? 'av2-row-selected' : ''}>
              <td><strong>{c.catalogId}</strong>{c.modifiedAt ? <small>Alterado em {c.modifiedAt}</small> : null}</td><td>{ctx}</td><td>{c.status || '—'}</td>
              <td><button type="button" className="ifo-link" onClick={() => onSelect(c.catalogId)}>Ver itens</button></td>
            </tr>
          );
        })}</tbody>
      </table>{!catalogs.length && <div className="access-empty">Nenhum catálogo retornado.</div>}</div>
    </section>
  );
}

// Diferencia "catálogo realmente vazio" de "falha na leitura": o iFood respondeu sem erro e sem itens x a leitura falhou.
export function DiagnosisBanner({ diagnosis }) {
  if (!diagnosis) return null;
  const meta = DIAGNOSIS[diagnosis.verdict] || { tone: 'warn', label: diagnosis.verdict };
  return <div className={`ifo-result ifo-result-${meta.tone}`} role="status"><strong>{meta.label}</strong><p>{diagnosis.message}</p></div>;
}

export function DiagnosticsPanel({ report }) {
  if (!report) return null;
  const meta = DIAGNOSIS[report.verdict] || { tone: 'warn', label: report.verdict };
  return (
    <section className="access-table-card ifo-block">
      <header className="access-section-heading"><div><h2>Diagnóstico da leitura do catálogo</h2><p>{meta.label}</p></div></header>
      <p className="ifo-muted">{report.message}</p>
      <div className="access-table-wrap"><table className="access-table">
        <thead><tr><th>Consulta ao iFood</th><th>Resultado</th><th>Categorias</th><th>Itens / registros</th></tr></thead>
        <tbody>{report.steps.map((step, index) => (
          <tr key={`${step.name}-${index}`}>
            <td><code>{step.name}</code></td>
            <td>{step.ok ? <span className="ifo-badge ifo-ok">OK</span> : <span className="ifo-badge ifo-manual">{step.error || 'erro'}</span>}{step.message ? <small>{step.message}</small> : null}</td>
            <td>{step.categories ?? '—'}</td><td>{step.items ?? step.count ?? '—'}</td>
          </tr>
        ))}</tbody>
      </table></div>
      <p className="ifo-muted">Somente a estrutura das respostas é considerada; nenhum valor do cardápio é copiado para este relatório.</p>
    </section>
  );
}

export function ReasonsSummary({ snapshot }) {
  const items = snapshot?.items || [];
  const counts = countByAvailability(items);
  const reasons = summarizeReasons(items);
  const source = reasonsSourceLabel(snapshot);
  return (
    <section className="access-table-card ifo-block">
      <header className="access-section-heading"><div><h2>Disponibilidade do catálogo</h2><p>{items.length} item(ns) em {snapshot?.summary?.categories ?? 0} categoria(s)</p></div></header>
      <div className="ifo-counts">{AVAILABILITY_ORDER.map((kind) => (
        <div key={kind} className={`ifo-count ifo-${AVAILABILITY[kind].tone}`}><strong>{counts[kind] || 0}</strong><span>{AVAILABILITY[kind].label}</span></div>
      ))}</div>
      <p className="ifo-muted">Status avaliado no canal {snapshot?.catalog?.statusContext || 'DEFAULT'} (contextos sem modificador herdam o status geral do item).
        {snapshot?.fetchedAt ? ` Leitura do iFood em ${new Date(snapshot.fetchedAt).toLocaleTimeString('pt-BR')}${snapshot.cached ? ' (em cache de poucos segundos)' : ''}.` : ''}</p>
      {source && <p className="ifo-muted">{source}</p>}
      {snapshot?.summary?.itemsWithRootContextDivergence > 0 && <p className="ifo-muted">{snapshot.summary.itemsWithRootContextDivergence} item(ns) com status geral diferente do status do canal (ex.: geral AVAILABLE, DEFAULT UNAVAILABLE): vale o status do canal.</p>}
      {snapshot?.summary?.itemsWithChannelDivergence > 0 && <p className="ifo-muted">{snapshot.summary.itemsWithChannelDivergence} item(ns) com status diferente entre canais (ex.: pausado só no WHITELABEL).</p>}
      {snapshot?.summary?.unavailableOptions > 0 && <p className="ifo-muted">{snapshot.summary.unavailableOptions} complemento(s) indisponível(is) dentro de itens.</p>}
      {snapshot?.summary?.unknownOptions > 0 && <p className="ifo-muted">{snapshot.summary.unknownOptions} complemento(s) sem status na leitura (não verificados).</p>}
      {reasons.length > 0 && (
        <div className="access-table-wrap"><table className="access-table">
          <caption className="ifo-caption">Motivos e estados que explicam a indisponibilidade</caption>
          <thead><tr><th>Código</th><th>Significado</th><th>Tipo</th><th>Nível</th><th>Itens</th></tr></thead>
          <tbody>{reasons.map((r) => (
            <tr key={r.code}><td><code>{r.code}</code></td>
              <td>{r.label}{!r.known && <small>código ainda não catalogado pelo portal</small>}{r.source === 'status' && <small>estado informado pelo iFood (status), sem código de motivo</small>}</td>
              <td><KindBadge kind={r.kind} /></td><td>{SCOPE_LABEL[r.scope] || r.scope}</td><td>{r.count}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </section>
  );
}

// `actions` (opcional) liga os botões Pausar/Reativar por linha; sem ele a tabela é somente leitura.
export function ItemsTable({ items, actions = null, scope = 'all' }) {
  if (!items.length) return <div className="access-empty">Nenhum item para este filtro.</div>;
  return (
    <div className="access-table-wrap"><table className="access-table ifo-items">
      <thead><tr><th>Item</th><th>Categoria</th><th>Preço</th><th>Situação</th><th>Motivos (código do iFood)</th>{actions && <th>Ação</th>}</tr></thead>
      <tbody>{items.map((item) => (
        <tr key={item.id || item.productId}>
          <td><strong>{item.name || `Produto ${item.productId || '—'}`}</strong>
            <small>{item.externalCode ? `Cód. ${item.externalCode} · ` : ''}{item.id || ''}</small>
            {item.optionGroups?.length > 0 && (
              <details className="ifo-options"><summary>{item.optionGroups.length} grupo(s) de adicionais{item.optionGroups.some((g) => g.unavailableOptions || g.pausedOptions) ? ' — há indisponíveis' : ''}{item.optionGroups.some((g) => g.unknownOptions) ? ' — há não verificados' : ''}</summary>
                {item.optionGroups.map((group) => (
                  <div key={group.id || group.name}><b>{group.name || 'Grupo'}</b> <small>{group.status || ''}</small>
                    <ul>{group.options.map((option) => {
                      const state = optionState(option);
                      return (
                        <li key={option.id || option.productId} className={option.available === false ? 'ifo-opt-paused' : ''}>
                          {option.name || `Produto ${option.productId || '—'}`} · {formatPrice(option.price)} · {option.status || '—'} · <span className={`ifo-badge ifo-${state.tone}`}>{state.label}</span>
                          {actions && canActOnOption(option) && option.id && item.id && <RowAction compact actions={actions} target={targetFromOption(item, group, option, { scope })} />}
                        </li>
                      );
                    })}</ul>
                  </div>
                ))}
              </details>
            )}
          </td>
          <td>{item.categoryName}{item.categoryStatus && item.categoryStatus !== 'AVAILABLE' ? <small>categoria {item.categoryStatus}</small> : null}</td><td>{formatPrice(item.price)}</td>
          <td><KindBadge kind={item.availability} /><small>{statusLine(item)}</small>
            {item.rootDiffersFromContext && <small>Status geral difere do status do canal</small>}
            {item.partialContexts && <small>Status diferente entre canais</small>}</td>
          <td>{item.reasons?.length ? item.reasons.map((r) => (
            <div key={r.code} className="ifo-reason"><code>{r.code}</code> <small>{r.label}{r.known === false ? ' (não catalogado)' : ''}{r.source === 'status' ? ' · estado do iFood, sem código de motivo' : ''}</small></div>
          )) : <small>{item.availability === 'unknown' ? 'sem status nem restrição na leitura' : '—'}</small>}</td>
          {actions && <td>{item.id ? <RowAction actions={actions} target={targetFromItem(item, { scope })} /> : <small>sem ID</small>}</td>}
        </tr>
      ))}</tbody>
    </table></div>
  );
}

// Administração da API oficial do iFood. A consulta (conexão, lojas, catálogo, disponibilidade) é somente leitura; as escritas
// de homologação ficam no painel próprio (IFoodHomologationPanel), travadas no servidor para a loja de teste. Nada aqui grava no banco.
export function IFoodOfficialPage() {
  const [status, setStatus] = useState(null);
  const [auth, setAuth] = useState(null);
  const [merchants, setMerchants] = useState(null);
  const [merchantId, setMerchantId] = useState('');
  const [overview, setOverview] = useState(null);
  const [catalogs, setCatalogs] = useState(null);
  const [catalogId, setCatalogId] = useState('');
  const [snapshot, setSnapshot] = useState(null);
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState({});
  const [kind, setKind] = useState('unavailable');
  const [query, setQuery] = useState('');
  const [report, setReport] = useState(null);

  const setErr = (key, value) => setErrors((prev) => ({ ...prev, [key]: value }));
  const setBusyKey = (key, value) => setBusy((prev) => ({ ...prev, [key]: value }));

  const connect = useCallback(async (force = false) => {
    setBusyKey('connect', true);
    setErr('status', ''); setErr('auth', ''); setErr('merchants', '');
    const st = await ifoodApi.status();
    if (st.ok) setStatus(st.data); else setErr('status', describeError(st));
    if (st.ok && st.data.configured) {
      const a = await ifoodApi.authCheck(force);
      if (a.ok) setAuth({ ok: true, expiresIn: a.data.expiresIn }); else { setAuth({ ok: false, message: describeError(a) }); }
      if (a.ok) {
        const m = await ifoodApi.merchants();
        if (m.ok) {
          setMerchants(m.data.merchants || []);
          setMerchantId((current) => current || (m.data.merchants?.[0]?.id ?? ''));
        } else setErr('merchants', describeError(m));
      }
    }
    setBusyKey('connect', false);
  }, []);
  useEffect(() => { connect(false); }, [connect]);

  useEffect(() => {
    if (!merchantId) return undefined;
    let alive = true;
    setOverview(null); setCatalogs(null); setSnapshot(null); setCatalogId(''); setReport(null); setErr('overview', ''); setErr('catalogs', '');
    ifoodApi.merchant(merchantId).then((r) => { if (alive) { if (r.ok) setOverview(r.data); else setErr('overview', describeError(r)); } });
    ifoodApi.catalogs(merchantId).then((r) => { if (alive) { if (r.ok) setCatalogs(r.data.catalogs || []); else setErr('catalogs', describeError(r)); } });
    return () => { alive = false; };
  }, [merchantId]);

  const loadCatalog = useCallback(async (id = catalogId, refresh = false) => {
    if (!merchantId) return;
    setBusyKey('catalog', true); setErr('catalog', '');
    const r = await ifoodApi.catalog(merchantId, { catalogId: id || undefined, refresh });
    if (r.ok) { setSnapshot(r.data); setCatalogId(r.data.catalog?.catalogId || id || ''); } else setErr('catalog', describeError(r));
    setBusyKey('catalog', false);
  }, [merchantId, catalogId]);

  const diagnose = useCallback(async () => {
    if (!merchantId) return;
    setBusyKey('diagnose', true); setErr('diagnose', '');
    const r = await ifoodApi.diagnostics(merchantId, catalogId || undefined);
    if (r.ok) setReport(r.data); else setErr('diagnose', describeError(r));
    setBusyKey('diagnose', false);
  }, [merchantId, catalogId]);

  // Travas de escrita (só informativo: o servidor revalida tudo a cada operação). Sem escrita liberada, os botões ficam desabilitados.
  const [guard, setGuard] = useState(null);
  useEffect(() => {
    if (!merchantId) return undefined;
    let alive = true;
    setGuard(null);
    homologationApi.status(merchantId).then((r) => { if (alive) setGuard(r.ok ? r.data : null); });
    return () => { alive = false; };
  }, [merchantId]);
  const [scope, setScope] = useState('all');
  const actions = useAvailabilityActions({ merchantId, catalogId, canWrite: guard?.canWrite, reload: () => loadCatalog(catalogId, false) });

  const selected = useMemo(() => (merchants || []).find((m) => m.id === merchantId) || null, [merchants, merchantId]);
  const visible = useMemo(() => filterItems(snapshot?.items || [], { kind, query }), [snapshot, kind, query]);
  const anyError = Object.values(errors).filter(Boolean);

  return (
    <section className="access-page ifo-page">
      <header className="access-hero">
        <div>
          <span className="eyebrow">INTEGRAÇÃO</span>
          <h1>API oficial do iFood</h1>
          <p>Diagnóstico de conexão, catálogo e disponibilidade. Os dados do portal continuam vindo do PostgreSQL; esta tela apenas consulta o iFood.</p>
        </div>
        <button type="button" onClick={() => connect(true)} disabled={busy.connect}>{busy.connect ? 'Verificando…' : 'Testar conexão novamente'}</button>
      </header>

      {status?.writesEnabled
        ? <div className="av2-banner" role="status"><strong>Modo homologação.</strong> As escritas no iFood estão habilitadas somente para a loja de teste (nunca em produção). Cada operação pede confirmação explícita e fica auditada; as demais lojas continuam somente leitura.</div>
        : <div className="av2-banner" role="status"><strong>Modo somente leitura.</strong> Nenhuma operação de escrita no iFood está habilitada neste ambiente: não é possível criar, pausar, reativar nem editar itens por aqui.</div>}
      {anyError.map((message) => <div key={message} className="identity-error" role="alert">{message}</div>)}

      <ConnectionCards status={status} auth={auth} merchants={merchants} selected={selected} />

      {merchants && merchants.length > 0 && (
        <section className="access-table-card ifo-block">
          <header className="access-section-heading"><div><h2>Loja</h2><p>Lojas autorizadas ao aplicativo{status?.restrictedToAllowlist ? ' (filtradas pela lista liberada)' : ''}</p></div></header>
          <select className="ifo-select" value={merchantId} onChange={(event) => setMerchantId(event.target.value)} aria-label="Loja">
            {merchants.map((m) => <option key={m.id} value={m.id}>{m.name} — {m.id}</option>)}
          </select>
        </section>
      )}

      <MerchantPanel overview={overview} />
      <CatalogsPanel catalogs={catalogs} selectedId={catalogId} onSelect={(id) => loadCatalog(id, false)} />

      {merchantId && catalogs && (
        <div className="ifo-actions">
          <button type="button" className="ifo-primary" onClick={() => loadCatalog(catalogId, false)} disabled={busy.catalog}>{busy.catalog ? 'Consultando o iFood…' : snapshot ? 'Recarregar catálogo' : 'Carregar produtos, adicionais e disponibilidade'}</button>
          {snapshot && <button type="button" className="ifo-link" onClick={() => loadCatalog(catalogId, true)} disabled={busy.catalog}>Ignorar cache (nova consulta)</button>}
          <button type="button" className="ifo-secondary" onClick={diagnose} disabled={busy.diagnose}>{busy.diagnose ? 'Diagnosticando…' : 'Diagnosticar leitura do catálogo'}</button>
          {snapshot?.cached && <small className="ifo-muted">Resultado em cache de poucos segundos.</small>}
        </div>
      )}
      {snapshot?.warnings?.length > 0 && <div className="av2-banner" role="status">{snapshot.warnings.join(' · ')}</div>}
      <DiagnosisBanner diagnosis={snapshot?.diagnosis} />
      <DiagnosticsPanel report={report} />

      {merchantId && catalogs && status?.configured && (
        <IFoodHomologationPanel merchantId={merchantId} merchantName={selected?.name} catalogs={catalogs} catalogId={catalogId} snapshot={snapshot}
          onReloadCatalog={() => loadCatalog(catalogId, true)} />
      )}

      {snapshot && (
        <>
          <ReasonsSummary snapshot={snapshot} />
          <section className="access-table-card ifo-block">
            <header className="access-section-heading"><div><h2>Produtos e adicionais</h2><p>{visible.length} de {snapshot.items.length} item(ns)</p></div></header>
            {guard && !guard.canWrite && <p className="ifo-muted">Pausar e reativar estão bloqueados neste ambiente: {guard.blockers?.[0] || 'escritas não liberadas'}</p>}
            <ActionResultCard actions={actions} />
            <div className="av2-tabs ifo-filters" role="tablist" aria-label="Filtro por situação">
              {KIND_FILTERS.map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={kind === id} className={kind === id ? 'active' : ''} onClick={() => setKind(id)}>{label}</button>)}
            </div>
            <div className="access-toolbar"><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Pesquisar item, categoria ou código de motivo…" aria-label="Pesquisar" /></div>
            <ItemsTable items={visible} actions={actions} scope={scope} />
            <ActionConfirm actions={actions} merchantName={selected?.name} snapshot={snapshot} scope={scope} onScope={setScope} />
          </section>
        </>
      )}
    </section>
  );
}
