import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { oplog } from '../utils/ifood-oplog.js';
import {
  VERDICT_LABEL, buildEvidenceDocument, describeWriteError, evidenceFileName, formatStamp, homologationApi, knownFromResult, makeLogEntry, mergeKnown,
} from '../utils/ifood-homologation.js';
import { BatchTab, CategoriesTab, ErrorsTab, ItemsTab, LanguagesTab, MerchantTab, PriceStatusTab } from './IFoodHomologationForms.jsx';

// Homologação do Catalog (e critérios de escrita do Merchant) DENTRO da aba "API iFood". As escritas só existem para a loja de
// teste, em Preview/desenvolvimento, com a flag ligada e depois de um "Confirmar e executar" explícito. O servidor revalida tudo.

const TABS = [
  ['estado', 'Estado e travas'], ['categorias', 'Categorias'], ['itens', 'Itens e adicionais'], ['preco', 'Preço e disponibilidade'],
  ['idiomas', 'Idiomas'], ['lotes', 'Lotes'], ['erros', 'Cenários de erro'], ['merchant', 'Merchant'], ['registro', 'Registro e evidências'],
];

function Clock() {
  const [now, setNow] = useState(() => formatStamp());
  useEffect(() => { const timer = setInterval(() => setNow(formatStamp()), 1000); return () => clearInterval(timer); }, []);
  return <span className="ifo-clock" title="Data e hora do computador (aparecem nos vídeos de homologação)">Relógio: {now}</span>;
}

export function GuardTab({ guard, error, onRefresh, showScript = true }) {
  if (error) return <div className="identity-error" role="alert">{error}</div>;
  if (!guard) return <p className="ifo-muted">Verificando as travas de segurança…</p>;
  const stageOk = guard.stage === 'preview' || guard.stage === 'development';
  const rows = [
    ['Ambiente do portal', guard.stage, stageOk, 'Escritas só em Preview da Vercel ou desenvolvimento — nunca em produção.'],
    ['Escritas habilitadas (IFOOD_WRITES_ENABLED)', guard.writesEnabled ? 'sim' : 'não', guard.writesEnabled, 'Desligada por padrão.'],
    ['Loja de teste configurada (IFOOD_TEST_MERCHANT_ID)', guard.testMerchantConfigured ? guard.testMerchantId : 'não definida', guard.testMerchantConfigured, 'Única loja que aceita escrita.'],
    ['A loja selecionada é a loja de teste', guard.merchantIsTest === null ? '—' : guard.merchantIsTest ? 'sim' : 'não', guard.merchantIsTest === true, 'Conferido no servidor a cada operação.'],
    ['Auditoria gravada no armazenamento do portal', guard.auditStorage ? 'sim' : 'não (somente no log do servidor)', guard.auditStorage, 'Um arquivo privado por operação.'],
  ];
  return (
    <div className="ifo-stack">
      {guard.canWrite
        ? <div className="ifo-result ifo-result-ok" role="status"><strong>Escritas liberadas somente para a loja de teste.</strong> Cada operação ainda pede a sua confirmação explícita e é auditada.</div>
        : <div className="ifo-result ifo-result-bad" role="alert"><strong>Escritas bloqueadas.</strong><ul className="ifo-fields">{guard.blockers.map((b) => <li key={b}>{b}</li>)}</ul></div>}
      <div className="access-table-wrap"><table className="access-table">
        <thead><tr><th>Trava</th><th>Situação</th><th>Observação</th></tr></thead>
        <tbody>{rows.map(([label, value, ok, hint]) => (
          <tr key={label}><td><strong>{label}</strong></td><td><span className={`ifo-badge ${ok ? 'ifo-ok' : 'ifo-manual'}`}>{ok ? '✓' : '✗'}</span> {value}</td><td><small>{hint}</small></td></tr>
        ))}</tbody>
      </table></div>
      <div className="ifo-row"><button type="button" className="ifo-secondary" onClick={onRefresh}>Reverificar travas</button></div>
      {showScript && <details open>
        <summary>Roteiro sugerido para gravar os vídeos</summary>
        <ol className="ifo-muted">
          <li>Categorias: criar e atualizar uma categoria.</li>
          <li>Itens e adicionais: criar um item simples e outro com dois grupos de adicionais; consultar cada um no iFood.</li>
          <li>Preço e disponibilidade: alterar o preço (geral e por contexto) e conferir a propagação; pausar e reativar.</li>
          <li>Idiomas: enviar pt-BR, es-CO e en-US com acentos e preços próprios.</li>
          <li>Lotes: alterar preço/status de 100 ou mais produtos e acompanhar o lote.</li>
          <li>Cenários de erro e validações locais; depois o módulo Merchant (interrupções e horários).</li>
          <li>Mantenha o relógio do computador visível e baixe as evidências ao final.</li>
        </ol>
      </details>}
    </div>
  );
}

export function ConfirmDialog({ spec, merchantName, merchantId, onConfirm, onCancel }) {
  useEffect(() => {
    const onKey = (event) => { if (event.key === 'Escape') onCancel(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onCancel]);
  return (
    <div className="ifo-backdrop" role="presentation">
      <div className="ifo-dialog" role="dialog" aria-modal="true" aria-labelledby="ifo-dialog-title">
        <h2 id="ifo-dialog-title">Confirmar escrita no iFood</h2>
        <p><strong>{spec.title}</strong></p>
        <dl className="ifo-dl">
          <dt>Loja de teste</dt><dd>{merchantName || '—'} · <code>{merchantId}</code></dd>
          <dt>Operação</dt><dd><code>{spec.method} …{spec.endpoint}</code></dd>
        </dl>
        <p className="ifo-warning">Esta ação altera a loja de teste no iFood de verdade e não tem desfazer automático. Será registrada na auditoria.</p>
        <details open><summary>Dados que serão enviados</summary><pre className="ifo-pre">{JSON.stringify(spec.preview, null, 2)}</pre></details>
        <div className="ifo-row">
          <button type="button" className="ifo-secondary" onClick={onCancel} autoFocus>Cancelar</button>
          <button type="button" className="ifo-primary" onClick={onConfirm}>Confirmar e executar</button>
        </div>
      </div>
    </div>
  );
}

export function LogTab({ log, onClear, onDownload }) {
  const [server, setServer] = useState(null);
  const [loading, setLoading] = useState(false);
  const loadServer = async () => {
    setLoading(true);
    const result = await homologationApi.audit(50);
    setServer(result.ok ? { records: result.data.records || [] } : { error: describeWriteError(result) });
    setLoading(false);
  };
  return (
    <div className="ifo-stack">
      <section className="ifo-form">
        <h3>Operações desta sessão ({log.length})</h3>
        <div className="ifo-row">
          <button type="button" className="ifo-primary" onClick={onDownload} disabled={!log.length}>Baixar evidências (JSON)</button>
          <button type="button" className="ifo-link" onClick={onClear} disabled={!log.length}>Limpar registro da tela</button>
        </div>
        <p className="ifo-muted">Cada linha traz a data e a hora do computador, o resultado e o que foi enviado/recebido. Nunca há token nem credencial.</p>
        {log.length > 0 ? (
          <div className="access-table-wrap"><table className="access-table">
            <thead><tr><th>Horário</th><th>Operação</th><th>Resultado</th><th>iFood</th><th>ms</th></tr></thead>
            <tbody>{log.map((entry) => (
              <tr key={entry.id}>
                <td>{entry.at}</td><td><strong>{entry.title}</strong></td>
                <td><span className={`ifo-badge ${entry.ok ? 'ifo-ok' : 'ifo-manual'}`}>{entry.ok ? 'OK' : 'ERRO'}</span> <small>{entry.message}</small>
                  <details><summary>Detalhes</summary><pre className="ifo-pre">{JSON.stringify({ enviado: entry.request, resposta: entry.response }, null, 2)}</pre></details></td>
                <td>{entry.upstreamStatus ? `HTTP ${entry.upstreamStatus}` : '—'}{entry.upstreamCode ? <small>{entry.upstreamCode}</small> : null}</td><td>{entry.durationMs ?? '—'}</td>
              </tr>
            ))}</tbody>
          </table></div>
        ) : <p className="ifo-muted">Nenhuma operação executada ainda.</p>}
      </section>
      <section className="ifo-form">
        <h3>Auditoria gravada no servidor</h3>
        <div className="ifo-row"><button type="button" className="ifo-secondary" onClick={loadServer} disabled={loading}>{loading ? 'Carregando…' : 'Carregar auditoria do servidor'}</button></div>
        {server?.error && <div className="identity-error" role="alert">{server.error}</div>}
        {server?.records && (server.records.length ? (
          <div className="access-table-wrap"><table className="access-table">
            <thead><tr><th>Início</th><th>Quem</th><th>Ação</th><th>Resultado</th><th>ms</th><th>Registro</th></tr></thead>
            <tbody>{server.records.map((r) => (
              <tr key={r.opId}><td>{r.startedAt}</td><td>{r.actor}</td><td>{r.action}</td><td>{r.outcome}{r.upstreamStatus ? ` · HTTP ${r.upstreamStatus}` : ''}{r.verification?.verdict ? ` · conferência: ${VERDICT_LABEL[r.verification.verdict] || r.verification.verdict}${r.verification.propagationMs != null ? ` (${r.verification.propagationMs} ms)` : ''}` : ''}</td><td>{r.durationMs ?? '—'}</td><td><code>{r.opId}</code></td></tr>
            ))}</tbody>
          </table></div>
        ) : <p className="ifo-muted">Nenhum registro encontrado (o armazenamento de auditoria pode estar indisponível; os eventos continuam no log do servidor).</p>)}
      </section>
    </div>
  );
}

// `sections` limita as abas (padrão: todas, a página Homologação iFood). `embedded` usa o painel dentro de outra página (Cardápio, Gestão
// da Loja): sem relógio nem atalho para as travas, mas com as mesmas travas, confirmação explícita, auditoria e registro de evidências.
export function IFoodHomologationPanel({ merchantId, merchantName, catalogs, catalogId, snapshot, onReloadCatalog, sections = null, embedded = false, title = '' }) {
  const tabs = useMemo(() => (sections ? TABS.filter(([id]) => sections.includes(id)) : TABS), [sections]);
  const firstTab = tabs[0]?.[0] || 'estado';
  const [guard, setGuard] = useState(null);
  const [guardError, setGuardError] = useState('');
  const [tab, setTab] = useState(firstTab);
  const [visited, setVisited] = useState(() => new Set([firstTab]));
  const log = useSyncExternalStore(oplog.subscribe, oplog.list, oplog.list);          // compartilhado com a tela de Disponibilidade
  const [results, setResults] = useState({});
  const [pending, setPending] = useState(null);
  const [running, setRunning] = useState('');
  const [known, setKnown] = useState({ categories: [], items: [] });

  const loadGuard = useCallback(async () => {
    setGuardError('');
    const result = await homologationApi.status(merchantId);
    if (result.ok) setGuard(result.data); else { setGuard(null); setGuardError(describeWriteError(result)); }
  }, [merchantId]);
  useEffect(() => { setGuard(null); setResults({}); setKnown({ categories: [], items: [] }); loadGuard(); }, [loadGuard]);

  const record = useCallback((title, result, preview) => {
    return oplog.add(makeLogEntry({ title, result, preview }));
  }, []);
  const ask = useCallback((spec) => setPending(spec), []);

  const confirm = async () => {
    const spec = pending;
    setPending(null);
    setRunning(spec.title);
    const result = await spec.run();
    setRunning('');
    const entry = record(spec.title, result, spec.preview);
    setResults((previous) => ({ ...previous, [spec.formId]: entry }));
    if (result.ok && spec.kind) setKnown((previous) => mergeKnown(previous, knownFromResult(spec.kind, result.data)));
    if (spec.after) spec.after(entry, result);
  };

  const categories = useMemo(() => mergeKnown({ categories: known.categories }, { categories: snapshot?.categories || [] }).categories, [known.categories, snapshot]);
  const items = useMemo(() => {
    const fromSnapshot = (snapshot?.items || []).map((i) => ({ id: i.id, productId: i.productId, name: i.name, externalCode: i.externalCode, price: i.price, categoryId: i.categoryId, optionGroups: i.optionGroups || [] }));
    return mergeKnown({ items: known.items }, { items: fromSnapshot }).items;
  }, [known.items, snapshot]);

  const canWrite = Boolean(guard?.canWrite);
  const ctx = { merchantId, merchantName, catalogs, catalogId, categories, items, canWrite, busy: Boolean(running), ask, record, results, describe: describeWriteError };

  const select = (id) => { setTab(id); setVisited((previous) => new Set(previous).add(id)); };
  const download = () => {
    const doc = buildEvidenceDocument({ merchantId, merchantName, guard, entries: log });
    const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = evidenceFileName();
    document.body.appendChild(link); link.click(); link.remove();
    URL.revokeObjectURL(url);
  };

  const content = {
    estado: <GuardTab guard={guard} error={guardError} onRefresh={loadGuard} />,
    categorias: <CategoriesTab ctx={ctx} />,
    itens: <ItemsTab ctx={ctx} />,
    preco: <PriceStatusTab ctx={ctx} />,
    idiomas: <LanguagesTab ctx={ctx} />,
    lotes: <BatchTab ctx={ctx} />,
    erros: <ErrorsTab ctx={ctx} />,
    merchant: <MerchantTab ctx={ctx} />,
    registro: <LogTab log={log} onClear={() => oplog.clear()} onDownload={download} />,
  };

  return (
    <section className={`access-table-card ifo-block ifo-homolog${embedded ? ' ifo-embedded' : ''}`} aria-label={embedded ? title || 'Operações do iFood' : 'Homologação do Catalog'}>
      <header className="access-section-heading">
        <div><h2>{title || 'Homologação do Catalog (loja de teste)'}</h2><p>{merchantName || 'Loja'}{embedded ? '' : <> · <code>{merchantId}</code></>}</p></div>
        <div className="ifo-row">{!embedded && <Clock />}<button type="button" className="ifo-secondary" onClick={onReloadCatalog}>Atualizar catálogo carregado</button></div>
      </header>
      {guard && !guard.canWrite && <div className="ifo-result ifo-result-bad" role="alert"><strong>Escritas bloqueadas neste momento.</strong> {guard.blockers[0]} {!embedded && <button type="button" className="ifo-link" onClick={() => select('estado')}>Ver todas as travas</button>}</div>}
      {running && <div className="av2-banner" role="status">Executando no iFood: {running}…</div>}
      {tabs.length > 1 && (
        <div className="av2-tabs ifo-filters" role="tablist" aria-label="Seções da homologação">
          {tabs.map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? 'active' : ''} onClick={() => select(id)}>{label}</button>)}
        </div>
      )}
      {tabs.map(([id]) => (visited.has(id) ? <div key={id} hidden={tab !== id} role="tabpanel">{content[id]}</div> : null))}
      {pending && <ConfirmDialog spec={pending} merchantName={merchantName} merchantId={merchantId} onConfirm={confirm} onCancel={() => setPending(null)} />}
    </section>
  );
}
