import { useCallback, useEffect, useRef, useState } from 'react';
import { ACTION_LABEL, changeAvailability, interpret, scopeChoices, scopeText, targetKey, toLogEntry } from '../../utils/ifood-availability.js';
import { AVAILABILITY } from '../../utils/ifood-official.js';
import { oplog } from '../../utils/ifood-oplog.js';
import { VerificationBlock } from '../../pages/IFoodHomologationForms.jsx';

// Pausar/reativar pela listagem. O operador vê nome, categoria, situação e motivo; UUIDs, corpo enviado, respostas e tentativas de
// leitura ficam recolhidos em "Detalhes técnicos" (somente administração). O servidor monta o PATCH, relê o iFood e diz o desfecho.

export function useAvailabilityActions({ merchantId, catalogId, canWrite, reload }) {
  const [pending, setPending] = useState(null);
  const [running, setRunning] = useState('');
  const [results, setResults] = useState({});
  const [last, setLast] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const merchantRef = useRef(merchantId);
  merchantRef.current = merchantId;

  useEffect(() => { setPending(null); setResults({}); setLast(null); setRefreshing(false); }, [merchantId, catalogId]);

  const ask = useCallback((target) => setPending(target), []);
  const cancel = useCallback(() => setPending(null), []);
  // `running` só termina DEPOIS da releitura da listagem: até lá nenhum botão aceita novo clique sobre dados que já mudaram. O
  // resultado aparece assim que o iFood responde (não espera a releitura); a tela avisa que a lista está sendo atualizada.
  const confirm = useCallback(async (target) => {
    setPending(null);
    const key = targetKey(target);
    setRunning(key);
    const startedIn = merchantId;
    const result = await changeAvailability(merchantId, target, catalogId);
    const entry = oplog.add(toLogEntry(target, result));                    // a evidência é sempre registrada, mesmo se a unidade mudou
    const record = { key, target, view: interpret(result, target), at: entry.at };
    const sameUnit = merchantRef.current === startedIn;                     // trocou de unidade durante a operação: não mostra o resultado na outra
    if (sameUnit) {
      setResults((previous) => ({ ...previous, [key]: record }));
      setLast(record);
      setRefreshing(true);
      try { await reloadRef.current?.(); } catch { /* a releitura mostra o próprio erro */ }     // consulta de novo: listagem e indicadores
      setRefreshing(false);
    }
    setRunning('');
    return record;
  }, [merchantId, catalogId]);

  return { pending, running, refreshing, results, last, ask, cancel, confirm, canWrite: Boolean(canWrite), dismissLast: () => setLast(null) };
}

const TONE_CLASS = { ok: 'ifo-result-ok', warn: 'ifo-result-warn', bad: 'ifo-result-bad' };

export function RowAction({ actions, target, compact = false }) {
  const key = targetKey(target);
  const busy = actions.running === key;
  const done = actions.results[key];
  const blocked = !actions.canWrite;
  const label = ACTION_LABEL[target.action];
  return (
    <span className={compact ? 'ifo-act ifo-act-compact' : 'ifo-act'}>
      <button type="button" className={target.action === 'reactivate' ? 'ifo-primary ifo-act-btn' : 'ifo-secondary ifo-act-btn'}
        disabled={blocked || Boolean(actions.running)} onClick={() => actions.ask(target)}
        title={blocked ? 'Escritas bloqueadas neste ambiente (loja de teste, Preview e flag habilitada são exigidos).' : `${label} no iFood`}>
        {busy ? 'Aguarde…' : label}
      </button>
      {done && <small className={`ifo-act-result ifo-act-${done.view.tone}`} title={done.view.message}>{done.view.title}</small>}
    </span>
  );
}

export function ActionConfirm({ actions, merchantName, snapshot, scope, onScope }) {
  const target = actions.pending;
  useEffect(() => {
    if (!target) return undefined;
    const onKey = (event) => { if (event.key === 'Escape') actions.cancel(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [target, actions]);
  if (!target) return null;
  const choices = scopeChoices(snapshot);
  const effective = { ...target, scope };
  const verb = ACTION_LABEL[target.action];
  const current = target.current || {};
  return (
    <div className="ifo-backdrop" role="presentation">
      <div className="ifo-dialog" role="dialog" aria-modal="true" aria-labelledby="ifo-act-title">
        <h2 id="ifo-act-title">{verb} «{target.name}»?</h2>
        <dl className="ifo-dl">
          <dt>Loja</dt><dd>{merchantName || '—'}</dd>
          <dt>{target.kind === 'item' ? 'Categoria' : 'Item › grupo'}</dt><dd>{target.category || '—'}</dd>
          <dt>Situação atual</dt><dd>{AVAILABILITY[current.availability]?.label || '—'}</dd>
          <dt>Canal</dt>
          <dd>{choices.length ? (
            <select className="ifo-select" value={scope} onChange={(event) => onScope(event.target.value)} aria-label="Canal da operação">
              {choices.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
            </select>
          ) : scopeText(scope, snapshot)}</dd>
        </dl>
        <p className="ifo-warning">Esta ação altera a loja de teste no iFood de verdade. O portal confere o resultado relendo o iFood e informa se o item
          realmente voltou a ficar {target.action === 'reactivate' ? 'disponível' : 'indisponível'}. Fica registrada na auditoria.</p>
        <div className="ifo-row">
          <button type="button" className="ifo-secondary" onClick={actions.cancel} autoFocus>Cancelar</button>
          <button type="button" className="ifo-primary" onClick={() => actions.confirm(effective)}>{verb}</button>
        </div>
      </div>
    </div>
  );
}

export function ActionResultCard({ actions, showTechnical = true }) {
  const record = actions.last;
  if (!record) return null;
  const { view, target } = record;
  const tech = view.technical;
  return (
    <div className={`ifo-result ifo-result-sticky ${TONE_CLASS[view.tone] || TONE_CLASS.warn}`} role={view.ok ? 'status' : 'alert'} data-testid="action-result">
      <header>
        <strong>{view.title}</strong><span>{ACTION_LABEL[target.action]} · {view.name || target.name}</span>
        <button type="button" className="ifo-link" onClick={actions.dismissLast}>Fechar</button>
      </header>
      <p>{view.message}</p>
      {actions.refreshing && <p className="ifo-muted ifo-refreshing" role="status">Atualizando a lista e os números a partir do iFood…</p>}
      {view.remaining.length > 0 && (
        <ul className="ifo-fields">{view.remaining.map((reason) => <li key={reason.code}><strong>{reason.label}</strong> <small>({reason.code})</small></li>)}</ul>
      )}
      {view.propagation?.confirmed && (
        <p className="ifo-muted">Conferência por leitura posterior: {view.propagation.propagationMs} ms — {view.propagation.withinLimit
          ? `dentro do limite de ${(view.propagation.limitMs || 2000) / 1000} s` : `FORA do limite de ${(view.propagation.limitMs || 2000) / 1000} s`}.</p>
      )}
      {showTechnical && tech && (
        <details>
          <summary>Detalhes técnicos (administração)</summary>
          {tech.verification && <VerificationBlock verification={tech.verification} />}
          <pre className="ifo-pre">{JSON.stringify({
            id: target.id, itemId: target.itemId, canais: view.scopeContexts, idAuditoria: tech.operation?.opId ?? null,
            enviado: tech.sent ?? null, plano: tech.plan ?? null, antes: view.before, depois: view.after,
            tentativasDeLeitura: tech.verification?.attemptsLog ?? [],
          }, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}
