import { AVAILABILITY, AVAILABILITY_ORDER, DIAGNOSIS, SCOPE_LABEL, countByAvailability, formatDuration, formatPrice, optionState, reasonsSourceLabel, statusLine, summarizeReasons } from '../utils/ifood-official.js';
import { RowAction } from '../components/ifood/AvailabilityActions.jsx';
import { KindBadge } from '../components/ifood/AvailabilityTable.jsx';
import { canActOnOption, targetFromItem, targetFromOption } from '../utils/ifood-availability.js';

// Peças de apresentação da leitura técnica do iFood (conexão, loja, catálogos, diagnóstico, motivos e tabela por item). As páginas da
// Gestão iFood (src/pages/ifood/*) as compõem; a navegação e o estado ficam em IFoodWorkspace. Nada aqui grava no banco.

export { KindBadge };

const MODE_LABEL = { read_only: 'somente leitura', homologation: 'homologação (escrita só na loja de teste)' };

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
