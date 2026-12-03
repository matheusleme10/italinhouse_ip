import { useCallback, useEffect, useRef, useState } from 'react';
import { homologationApi } from '../../utils/ifood-homologation.js';
import { oplog } from '../../utils/ifood-oplog.js';
import {
  MAX_SHIFTS, SCHEDULE_DAYS, addRow, buildBody, describeShift, interpretSchedule, normalizeShifts, patchRow, removeRow, sampleDraft,
  saveSchedule, scheduleLogEntry, scheduleSummary, scheduleTarget, shiftCountText, shiftsEqual, toDraft, toggleDay, validateDraft,
} from '../../utils/ifood-schedule.js';
import { VerificationBlock } from '../../pages/IFoodHomologationForms.jsx';

// Agenda de disponibilidade do produto, dentro dos detalhes do produto na página Cardápio. O operador vê turnos e dias; o corpo do
// PATCH (somente `shifts`), a leitura posterior e os campos conferidos ficam em "Detalhes técnicos" (administração). O servidor é
// quem aplica as travas, envia o merge patch e diz se a agenda realmente apareceu — e se preço/status/adicionais continuaram iguais.

export function useScheduleEditor({ merchantId, catalogId, canWrite, reload }) {
  const [editing, setEditing] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [running, setRunning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [last, setLast] = useState(null);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const merchantRef = useRef(merchantId);
  merchantRef.current = merchantId;

  useEffect(() => { setEditing(null); setConfirming(false); setLast(null); setRefreshing(false); }, [merchantId, catalogId]);

  // Abre o editor com a agenda da última leitura do catálogo e, em seguida, relê o produto no iFood: salvar SUBSTITUI a lista de turnos,
  // então o rascunho parte do que o iFood tem agora (não de uma leitura antiga).
  const open = useCallback(async (item) => {
    const startedIn = merchantId;
    const listed = Array.isArray(item.shifts) ? item.shifts : null;
    setConfirming(false);
    setEditing({ id: item.id, name: item.name || 'Produto', draft: toDraft(listed), original: listed, loading: true, note: '' });
    const result = await homologationApi.item(merchantId, item.id);
    if (merchantRef.current !== startedIn) return;
    setEditing((previous) => {
      if (!previous || previous.id !== item.id) return previous;
      if (!result.ok) return { ...previous, loading: false, note: 'Não foi possível reler o produto no iFood agora; a agenda mostrada vem da última leitura do catálogo.' };
      const fresh = normalizeShifts(result.data?.item?.shifts);
      if (fresh === null) return { ...previous, loading: false, note: '' };
      const changed = !shiftsEqual(fresh, listed ?? []);
      return { ...previous, loading: false, original: fresh, draft: changed ? toDraft(fresh) : previous.draft, note: changed ? 'A agenda foi atualizada com a leitura do iFood feita agora.' : '' };
    });
  }, [merchantId]);

  const close = useCallback(() => { setEditing(null); setConfirming(false); }, []);
  const update = useCallback((change) => setEditing((previous) => (previous ? { ...previous, draft: change(previous.draft) } : previous)), []);
  const requestSave = useCallback(() => setConfirming(true), []);
  const cancelConfirm = useCallback(() => setConfirming(false), []);

  // `running` só termina DEPOIS da releitura do catálogo (a lista mostra a agenda que o iFood tem de fato).
  const confirm = useCallback(async () => {
    const current = editing;
    if (!current) return null;
    setConfirming(false);
    setRunning(true);
    const startedIn = merchantId;
    const target = scheduleTarget({ id: current.id, name: current.name });
    const result = await saveSchedule(merchantId, current.id, current.draft);
    const entry = oplog.add(scheduleLogEntry(target, current.draft, result));            // a evidência é sempre registrada
    const record = { key: current.id, target, view: interpretSchedule(result, target), at: entry.at };
    if (merchantRef.current === startedIn) {
      setLast(record);
      if (record.view.ok) setEditing(null);                                               // sucesso fecha o editor; falha mantém o rascunho
      if (result.ok || result.data?.detail?.operation) {
        setRefreshing(true);
        try { await reloadRef.current?.(); } catch { /* a releitura mostra o próprio erro */ }
        setRefreshing(false);
      }
    }
    setRunning(false);
    return record;
  }, [editing, merchantId]);

  return { editing, confirming, running, refreshing, last, open, close, update, requestSave, cancelConfirm, confirm, canWrite: Boolean(canWrite), dismissLast: () => setLast(null) };
}

// ------------------------------------------------------------------ a célula do produto (resumo + editor)
export function ScheduleCell({ item, editor = null, canEdit = false }) {
  const summary = scheduleSummary(item.shifts);
  const shifts = Array.isArray(item.shifts) ? item.shifts : [];
  const isEditing = editor?.editing?.id === item.id;
  const blocked = !editor?.canWrite || Boolean(editor?.running);
  return (
    <details className="ifo-options ifo-sched" data-testid="schedule-cell">
      <summary className={`ifo-sched-sum ifo-sched-${summary.tone}`}>{summary.label}</summary>
      {shifts.length > 0 && <ul className="ifo-sched-list">{shifts.map((shift) => <li key={`${shift.startTime}-${shift.endTime}-${describeShift(shift)}`}>{describeShift(shift)}</li>)}</ul>}
      {item.shifts === null && <p className="ifo-muted">O iFood não informou a agenda deste produto na listagem.</p>}
      {item.shifts !== null && shifts.length === 0 && <p className="ifo-muted">Nenhum turno programado: a agenda não restringe a venda.</p>}
      {canEdit && editor && item.id && !isEditing && (
        <button type="button" className="ifo-secondary ifo-act-btn" disabled={blocked} onClick={() => editor.open(item)}
          title={editor.canWrite ? 'Editar a agenda de disponibilidade deste produto' : 'Escritas bloqueadas neste ambiente (loja de teste, Preview e flag habilitada são exigidos).'}>Editar agenda</button>
      )}
      {isEditing && <ScheduleForm editor={editor} />}
    </details>
  );
}

function RowErrors({ errors }) {
  const messages = Object.values(errors || {});
  if (!messages.length) return null;
  return <ul className="ifo-sched-errors" role="alert">{messages.map((message) => <li key={message}>{message}</li>)}</ul>;
}

function ScheduleForm({ editor }) {
  const { editing } = editor;
  const check = validateDraft(editing.draft);
  const dirty = !shiftsEqual(buildBody(editing.draft).shifts, editing.original ?? []) || editing.original === null;
  const locked = editing.loading || editor.running;
  return (
    <div className="ifo-sched-form" data-testid="schedule-form">
      {editing.loading && <p className="ifo-muted" role="status">Lendo a agenda atual no iFood…</p>}
      {editing.note && <p className="ifo-muted" role="status">{editing.note}</p>}
      {editing.draft.map((row, index) => (
        <fieldset key={row.key} className="ifo-sched-row" disabled={locked}>
          <legend>Turno {index + 1}</legend>
          <label>Início
            <input type="time" value={row.startTime} onChange={(event) => editor.update((draft) => patchRow(draft, row.key, { startTime: event.target.value }))} aria-label={`Início do turno ${index + 1}`} />
          </label>
          <label>Fim
            <input type="time" value={row.endTime} onChange={(event) => editor.update((draft) => patchRow(draft, row.key, { endTime: event.target.value }))} aria-label={`Fim do turno ${index + 1}`} />
          </label>
          <div className="ifo-sched-days" role="group" aria-label={`Dias do turno ${index + 1}`}>
            {SCHEDULE_DAYS.map(([day, full, short]) => (
              <label key={day} className={row[day] ? 'ifo-sched-day on' : 'ifo-sched-day'} title={full}>
                <input type="checkbox" checked={row[day] === true} onChange={() => editor.update((draft) => toggleDay(draft, row.key, day))} aria-label={`${full} (turno ${index + 1})`} />
                <span aria-hidden="true">{short}</span>
              </label>
            ))}
          </div>
          <button type="button" className="ifo-link" disabled={editing.draft.length <= 1} onClick={() => editor.update((draft) => removeRow(draft, row.key))}>Remover turno</button>
          <RowErrors errors={check.rows[row.key]} />
        </fieldset>
      ))}
      {check.general.map((message) => <p key={message} className="ifo-sched-errors" role="alert">{message}</p>)}
      <div className="ifo-row">
        <button type="button" className="ifo-secondary ifo-act-btn" disabled={locked || editing.draft.length >= MAX_SHIFTS} onClick={() => editor.update(addRow)}>Adicionar turno</button>
        <button type="button" className="ifo-secondary ifo-act-btn" disabled={locked} onClick={() => editor.update(sampleDraft)}
          title="Valor de exemplo da documentação do iFood">Todos os dias, 00:00–23:59</button>
      </div>
      <p className="ifo-muted">Só a agenda é enviada: preço, situação e adicionais do produto não são alterados. Turnos não passam da meia-noite (use dois turnos).
        O iFood não documenta como remover a agenda inteira, por isso o portal sempre mantém ao menos um turno.</p>
      <div className="ifo-row">
        <button type="button" className="ifo-secondary" onClick={editor.close} disabled={editor.running}>Cancelar</button>
        <button type="button" className="ifo-primary" disabled={!check.ok || !dirty || locked || !editor.canWrite} onClick={editor.requestSave}
          title={!editor.canWrite ? 'Escritas bloqueadas neste ambiente.' : !dirty ? 'A agenda já está assim.' : 'Revisar e salvar a agenda'}>
          {editor.running ? 'Aguarde…' : 'Salvar agenda'}
        </button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ confirmação e resultado
export function ScheduleConfirm({ editor, merchantName }) {
  const { editing } = editor;
  const open = Boolean(editing && editor.confirming);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => { if (event.key === 'Escape') editor.cancelConfirm(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, editor]);
  if (!open) return null;
  const wanted = buildBody(editing.draft).shifts;
  const current = Array.isArray(editing.original) ? editing.original : null;
  return (
    <div className="ifo-backdrop" role="presentation">
      <div className="ifo-dialog" role="dialog" aria-modal="true" aria-labelledby="ifo-sched-title">
        <h2 id="ifo-sched-title">Salvar a agenda de «{editing.name}»?</h2>
        <dl className="ifo-dl">
          <dt>Loja</dt><dd>{merchantName || '—'}</dd>
          <dt>Agenda atual</dt><dd>{current === null ? 'Não informada pelo iFood' : current.length ? <ul className="ifo-sched-list">{current.map((s) => <li key={describeShift(s)}>{describeShift(s)}</li>)}</ul> : 'Sem agenda'}</dd>
          <dt>Nova agenda ({shiftCountText(wanted.length)})</dt><dd><ul className="ifo-sched-list">{wanted.map((s) => <li key={describeShift(s)}>{describeShift(s)}</li>)}</ul></dd>
        </dl>
        <p className="ifo-warning">Esta ação altera a loja de teste no iFood de verdade e substitui a lista de turnos do produto. O portal envia somente a agenda
          (preço, situação e adicionais não são enviados), relê o produto e informa se a agenda realmente apareceu e se os demais campos continuaram iguais. Fica registrada na auditoria.</p>
        <div className="ifo-row">
          <button type="button" className="ifo-secondary" onClick={editor.cancelConfirm} autoFocus>Cancelar</button>
          <button type="button" className="ifo-primary" onClick={editor.confirm}>Salvar agenda</button>
        </div>
      </div>
    </div>
  );
}

const TONE_CLASS = { ok: 'ifo-result-ok', warn: 'ifo-result-warn', bad: 'ifo-result-bad' };

export function ScheduleResultCard({ editor, showTechnical = true }) {
  const record = editor.last;
  if (!record) return null;
  const { view, target } = record;
  const tech = view.technical;
  const integrity = view.integrity;
  return (
    <div className={`ifo-result ifo-result-sticky ${TONE_CLASS[view.tone] || TONE_CLASS.warn}`} role={view.ok ? 'status' : 'alert'} data-testid="schedule-result">
      <header>
        <strong>{view.title}</strong><span>Agenda · {view.name || target.name}</span>
        <button type="button" className="ifo-link" onClick={editor.dismissLast}>Fechar</button>
      </header>
      <p>{view.message}</p>
      {editor.refreshing && <p className="ifo-muted ifo-refreshing" role="status">Atualizando a lista a partir do iFood…</p>}
      {view.propagation?.confirmed && (
        <p className="ifo-muted">Conferência por leitura posterior: {view.propagation.propagationMs} ms — {view.propagation.withinLimit
          ? `dentro do limite de ${(view.propagation.limitMs || 2000) / 1000} s` : `FORA do limite de ${(view.propagation.limitMs || 2000) / 1000} s`}.</p>
      )}
      {integrity && (
        <p className="ifo-muted">{integrity.ok ? 'Preço, situação, código, categoria, canais, adicionais e produtos: sem alteração entre a leitura anterior e a posterior.'
          : `Campos que mudaram fora da agenda: ${integrity.changed.join(', ')}.`}</p>
      )}
      {Array.isArray(view.after?.shifts) && view.after.shifts.length > 0 && (
        <ul className="ifo-fields">{view.after.shifts.map((shift) => <li key={describeShift(shift)}>{describeShift(shift)}</li>)}</ul>
      )}
      {showTechnical && tech && (
        <details>
          <summary>Detalhes técnicos (administração)</summary>
          {tech.verification && <VerificationBlock verification={tech.verification} />}
          <pre className="ifo-pre">{JSON.stringify({
            itemId: target.itemId, idAuditoria: tech.operation?.opId ?? null, enviado: tech.sent ?? null, antes: view.before, solicitado: view.requested ?? null,
            depois: view.after, integridade: integrity, tentativasDeLeitura: tech.verification?.attemptsLog ?? [],
          }, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}
