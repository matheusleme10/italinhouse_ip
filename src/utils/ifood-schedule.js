// Agenda de disponibilidade do produto (`item.shifts`, Catalog v2): regras de apresentação e validação ANTES de enviar. O servidor
// valida de novo (mesmas regras), monta o PATCH com SOMENTE `shifts`, relê o item e diz o desfecho; aqui nada vai ao iFood sem passar
// por ele. Contrato documentado: turno = { startTime, endTime, monday…sunday } (horário "HH:mm", dias booleanos, todos obrigatórios).
// Não documentado (por isso NÃO oferecido na tela): virada de meia-noite, datas especiais, limpar a agenda, fuso horário.
import { describeWriteError, homologationApi, makeLogEntry } from './ifood-homologation.js';

export const SCHEDULE_DAYS = [
  ['monday', 'Segunda', 'Seg'], ['tuesday', 'Terça', 'Ter'], ['wednesday', 'Quarta', 'Qua'], ['thursday', 'Quinta', 'Qui'],
  ['friday', 'Sexta', 'Sex'], ['saturday', 'Sábado', 'Sáb'], ['sunday', 'Domingo', 'Dom'],
];
export const DAY_KEYS = SCHEDULE_DAYS.map(([key]) => key);
export const MAX_SHIFTS = 10;                                   // limite do PORTAL (o iFood não informa máximo)
const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;
const HHMM_READ = /^([01]\d|2[0-3]):[0-5]\d(:00)?$/;            // leitura tolera "HH:mm:00"; o envio é sempre "HH:mm"

const allDays = (value) => Object.fromEntries(DAY_KEYS.map((key) => [key, value]));
// Valor de exemplo da documentação do iFood (todos os dias, 00:00–23:59).
export const OFFICIAL_SAMPLE = { startTime: '00:00', endTime: '23:59', ...allDays(true) };
let counter = 0;
const nextKey = () => `s${Date.now().toString(36)}${(counter += 1)}`;

const minutes = (value) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));

// Agenda como o iFood devolve -> lista normalizada e ordenada; `null` = ausente/ilegível; `[]` = sem agenda.
export function normalizeShifts(raw) {
  if (!Array.isArray(raw)) return null;
  const out = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') return null;
    const start = String(entry.startTime ?? '');
    const end = String(entry.endTime ?? '');
    if (!HHMM_READ.test(start) || !HHMM_READ.test(end)) return null;
    out.push({ startTime: start.slice(0, 5), endTime: end.slice(0, 5), ...Object.fromEntries(DAY_KEYS.map((key) => [key, entry[key] === true])) });
  }
  const signature = (s) => `${s.startTime}|${s.endTime}|${DAY_KEYS.map((key) => (s[key] ? 1 : 0)).join('')}`;
  return out.sort((a, b) => (signature(a) < signature(b) ? -1 : signature(a) > signature(b) ? 1 : 0));
}

export const shiftsEqual = (a, b) => {
  const left = normalizeShifts(a);
  const right = normalizeShifts(b);
  return left !== null && right !== null && JSON.stringify(left) === JSON.stringify(right);
};

// ------------------------------------------------------------------ rascunho (o que a tela edita)
export const newShift = (overrides = {}) => ({ key: nextKey(), startTime: '11:00', endTime: '15:00', ...allDays(true), ...overrides });
export const toDraft = (shifts) => (Array.isArray(shifts) && shifts.length ? shifts.map((s) => ({ key: nextKey(), ...s })) : [newShift()]);
export const sampleDraft = () => [{ key: nextKey(), ...OFFICIAL_SAMPLE }];

export function toggleDay(draft, key, day) {
  return draft.map((row) => (row.key === key ? { ...row, [day]: !row[day] } : row));
}
export const patchRow = (draft, key, patch) => draft.map((row) => (row.key === key ? { ...row, ...patch } : row));
export const addRow = (draft) => (draft.length >= MAX_SHIFTS ? draft : [...draft, newShift()]);
export const removeRow = (draft, key) => (draft.length <= 1 ? draft : draft.filter((row) => row.key !== key));   // sempre resta um turno: limpar a agenda não é documentado

// Mesmas regras do servidor (`item_schedule_body`). Devolve erros por turno e gerais; `ok` = pode abrir a confirmação.
export function validateDraft(draft) {
  const rows = {};
  const general = [];
  const add = (key, field, message) => { rows[key] = { ...(rows[key] || {}), [field]: rows[key]?.[field] || message }; };
  if (!Array.isArray(draft) || !draft.length) general.push('Informe ao menos um turno.');
  else if (draft.length > MAX_SHIFTS) general.push(`No máximo ${MAX_SHIFTS} turnos por produto.`);
  const byDay = Object.fromEntries(DAY_KEYS.map((day) => [day, []]));
  (draft || []).forEach((row) => {
    const startOk = HHMM.test(String(row.startTime ?? ''));
    const endOk = HHMM.test(String(row.endTime ?? ''));
    if (!startOk) add(row.key, 'startTime', 'Informe o início (HH:mm).');
    if (!endOk) add(row.key, 'endTime', 'Informe o fim (HH:mm).');
    const days = DAY_KEYS.filter((day) => row[day] === true);
    if (!days.length) add(row.key, 'days', 'Marque ao menos um dia da semana.');
    if (startOk && endOk) {
      const begin = minutes(row.startTime);
      const finish = minutes(row.endTime);
      if (finish <= begin) add(row.key, 'endTime', 'O fim deve ser depois do início (para passar da meia-noite, crie dois turnos).');
      else {
        days.forEach((day) => {
          if (byDay[day].some(([otherBegin, otherEnd]) => begin < otherEnd && otherBegin < finish)) add(row.key, 'startTime', `Sobrepõe outro turno de ${SCHEDULE_DAYS.find(([k]) => k === day)[1].toLowerCase()}.`);
          byDay[day].push([begin, finish]);
        });
      }
    }
  });
  return { ok: !general.length && !Object.keys(rows).length, rows, general };
}

// Corpo enviado ao portal: exatamente o contrato (nenhum campo local, como `key`, sai da tela).
export const buildBody = (draft) => ({ shifts: draft.map((row) => ({ startTime: row.startTime, endTime: row.endTime, ...Object.fromEntries(DAY_KEYS.map((day) => [day, row[day] === true])) })) });

// ------------------------------------------------------------------ texto para o operador
export function describeDays(shift) {
  const picked = DAY_KEYS.map((day) => Boolean(shift[day]));
  if (picked.every(Boolean)) return 'Todos os dias';
  const runs = [];
  picked.forEach((on, index) => {
    if (!on) return;
    const last = runs[runs.length - 1];
    if (last && last.end === index - 1) last.end = index; else runs.push({ start: index, end: index });
  });
  const short = (index) => SCHEDULE_DAYS[index][2];
  const parts = [];
  runs.forEach(({ start, end }) => {
    if (start === end) parts.push(short(start));
    else if (end === start + 1) parts.push(`${short(start)} e ${short(end)}`);
    else parts.push(`${short(start)} a ${short(end)}`);
  });
  return parts.join(', ') || 'Nenhum dia';
}

export const describeShift = (shift) => `${describeDays(shift)} · ${shift.startTime} às ${shift.endTime}`;
export const shiftCountText = (count) => (count === 1 ? '1 turno' : `${count} turnos`);

// Resumo da linha do produto. `null` = o iFood não informou a agenda (o portal não afirma "sem agenda" sem ter lido o campo).
export function scheduleSummary(shifts) {
  if (shifts === null || shifts === undefined) return { label: 'Agenda não informada', tone: 'muted', count: null };
  if (!shifts.length) return { label: 'Sem agenda', tone: 'muted', count: 0 };
  return { label: shiftCountText(shifts.length), tone: 'ok', count: shifts.length };
}

// ------------------------------------------------------------------ chamada, desfecho e evidência
export const scheduleTarget = (item) => ({ kind: 'schedule', action: 'schedule', id: item.id, itemId: item.id, name: item.name || 'Produto' });

export async function saveSchedule(merchantId, itemId, draft) {
  return homologationApi.setItemSchedule(merchantId, itemId, buildBody(draft));
}

export const OUTCOME = {
  confirmed: { label: 'Agenda salva e confirmada', tone: 'ok', ok: true },
  unchanged: { label: 'Nada a alterar', tone: 'ok', ok: true },
  not_confirmed: { label: 'Agenda não confirmada', tone: 'bad', ok: false },
  unverified: { label: 'Agenda enviada, sem conferência', tone: 'warn', ok: false },
  altered: { label: 'Agenda confirmada, mas outros campos mudaram', tone: 'bad', ok: false },
};

export function interpretSchedule(result, target) {
  if (!result?.ok) {
    return { ok: false, outcome: 'error', tone: 'bad', title: 'Agenda não salva', message: describeWriteError(result), propagation: null, integrity: null,
      technical: result?.data?.detail?.operation ? { operation: result.data.detail.operation } : null, name: target?.name || null, before: null, after: null };
  }
  const data = result.data || {};
  const meta = OUTCOME[data.outcome] || OUTCOME.unverified;
  return { ok: Boolean(data.ok), outcome: data.outcome, tone: data.tone || meta.tone, title: meta.label, message: data.message || '', propagation: data.propagation || null,
    integrity: data.integrity || null, before: data.before || null, after: data.after || null, requested: data.requested || null, technical: data.technical || null,
    name: data.name || target?.name || null };
}

// Mesma estrutura do registro de homologação (evidências): o servidor devolve `operation`/`verification` dentro de `technical`.
export function scheduleLogEntry(target, draft, result, now = new Date()) {
  const data = result?.data || {};
  const technical = data.technical || {};
  const shaped = result?.ok ? { ...result, data: { operation: technical.operation, verification: technical.verification, message: data.message, outcome: data.outcome } } : result;
  const body = buildBody(draft);
  const entry = makeLogEntry({ title: `Agenda de «${target.name}» (${shiftCountText(body.shifts.length)})`, result: shaped, preview: technical.sent ?? body, now });
  if (result?.ok) {
    entry.ok = Boolean(data.ok);                                         // pedido aceito pelo iFood != agenda aparecendo na leitura posterior
    entry.kind = data.outcome || entry.kind;
    entry.message = data.message || entry.message;
    entry.response = { outcome: data.outcome, message: data.message, propagation: data.propagation, integrity: data.integrity, before: data.before, after: data.after };
  }
  return entry;
}
