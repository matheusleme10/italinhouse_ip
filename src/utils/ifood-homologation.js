// Homologação do Catalog do iFood (escritas SÓ na loja de teste): cliente das rotas administrativas, montagem dos corpos
// a partir dos formulários, tradução de erros e registros de evidência. Nada aqui guarda token ou credencial: o servidor
// é quem autentica no iFood e quem aplica as travas (administrador, estágio, flag, loja de teste, confirmação).
import { describeError, formatPrice } from './ifood-official.js';

export const CONFIRM_HEADER = 'X-Portal-Confirm-Write';
const BASE = '/api/ifood/official/homologation';
const enc = encodeURIComponent;

async function call(method, path, { body, confirm } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (confirm) headers[CONFIRM_HEADER] = confirm;                    // só as escritas, depois da confirmação do administrador
  try {
    const response = await fetch(`${BASE}${path}`, {
      method, credentials: 'same-origin', headers, body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    return { ok: response.ok, status: response.status, data, retryAfter: Number(response.headers.get('retry-after')) || null };
  } catch {
    return { ok: false, status: 0, data: null, retryAfter: null };
  }
}

const read = (path) => call('GET', path);
// Escrita: o cabeçalho de confirmação carrega o ID da loja confirmada na tela (o servidor compara com a loja de teste).
const write = (method, merchantId, path, body) => call(method, `/merchants/${enc(merchantId)}${path}`, { body: method === 'DELETE' ? undefined : (body ?? {}), confirm: merchantId });

export const homologationApi = {
  status: (merchantId) => read(`/status${merchantId ? `?merchantId=${enc(merchantId)}` : ''}`),
  audit: (limit = 50) => read(`/audit?limit=${Number(limit) || 50}`),
  item: (merchantId, itemId) => read(`/merchants/${enc(merchantId)}/items/${enc(itemId)}`),
  batch: (merchantId, batchId) => read(`/merchants/${enc(merchantId)}/batch/${enc(batchId)}`),
  interruptions: (merchantId) => read(`/merchants/${enc(merchantId)}/interruptions`),
  openingHours: (merchantId) => read(`/merchants/${enc(merchantId)}/opening-hours`),
  createCategory: (m, catalogId, body) => write('POST', m, `/catalogs/${enc(catalogId)}/categories`, body),
  updateCategory: (m, catalogId, categoryId, body) => write('PATCH', m, `/catalogs/${enc(catalogId)}/categories/${enc(categoryId)}`, body),
  upsertItem: (m, body) => write('PUT', m, '/items', body),
  upsertLanguages: (m, body) => write('POST', m, '/items/languages', body),
  itemPrice: (m, itemId, body) => write('PATCH', m, `/items/${enc(itemId)}/price`, body),
  itemStatus: (m, itemId, body) => write('PATCH', m, `/items/${enc(itemId)}/status`, body),
  optionPrice: (m, optionId, body) => write('PATCH', m, `/options/${enc(optionId)}/price`, body),
  optionStatus: (m, optionId, body) => write('PATCH', m, `/options/${enc(optionId)}/status`, body),
  // Pausar/reativar pela listagem: o servidor monta o PATCH a partir do estado real do item (nada de UUID/payload na tela).
  changeAvailability: (m, kind, id, body) => write('POST', m, `/availability/${enc(kind)}/${enc(id)}`, body),
  // Agenda de disponibilidade do produto: o corpo tem SOMENTE `shifts`; o servidor envia `PATCH /items/{id}` (merge patch) e relê o item.
  setItemSchedule: (m, itemId, body) => write('PATCH', m, `/items/${enc(itemId)}/schedule`, body),
  batchUpdate: (m, kind, body) => write('POST', m, `/batch/${enc(kind)}`, body),
  scenario: (m, name, body) => write('POST', m, `/error-scenarios/${enc(name)}`, body),
  createInterruption: (m, body) => write('POST', m, '/interruptions', body),
  deleteInterruption: (m, id) => write('DELETE', m, `/interruptions/${enc(id)}`, undefined),
  putOpeningHours: (m, body) => write('PUT', m, '/opening-hours', body),
};

// ------------------------------------------------------------------ constantes dos formulários
export const CONTEXTS = [['DEFAULT', 'Delivery (DEFAULT)'], ['WHITELABEL', 'Cardápio digital (WHITELABEL)'], ['INDOOR', 'Salão (INDOOR)']];
export const GROUP_TYPES = [['SPECIFICATION', 'Especificação'], ['INGREDIENTS', 'Ingredientes'], ['OFFER_UNIT', 'Unidade de oferta'], ['CUTLERY', 'Talheres']];
export const LOCALES = [['pt-BR', 'Português (Brasil)'], ['es-CO', 'Español (Colombia)'], ['en-US', 'English (US)']];
export const WEEK_DAYS = [['MONDAY', 'Segunda'], ['TUESDAY', 'Terça'], ['WEDNESDAY', 'Quarta'], ['THURSDAY', 'Quinta'], ['FRIDAY', 'Sexta'], ['SATURDAY', 'Sábado'], ['SUNDAY', 'Domingo']];
export const LIMITS = { title: 100, description: 500, batch: 500 };
export const SCENARIOS = [
  { id: 'item_not_found', label: 'Item inexistente', does: 'Altera o status de um item com ID que não existe.', expected: '404 NOT_FOUND', needs: [] },
  { id: 'missing_fields', label: 'Campos obrigatórios ausentes', does: 'Envia um item sem produtos, grupos nem opções.', expected: '400 VALIDATION_ERROR', needs: [] },
  { id: 'invalid_price', label: 'Preço inválido', does: 'Envia um item com preço negativo (-1).', expected: '400 VALIDATION_ERROR', needs: ['categoryId'] },
  { id: 'invalid_json', label: 'JSON inválido', does: 'Envia um corpo JSON truncado.', expected: '400 (corpo ilegível)', needs: [] },
  { id: 'duplicate_external_code', label: 'Código externo duplicado', does: 'Cria um item reutilizando o código externo de outro.', expected: '409 CONFLICT (ou reaproveitamento)', needs: ['categoryId', 'externalCode'] },
];
// UUID v4 válido, usado só para exercitar a validação local sem depender de nenhuma categoria real.
export const PLACEHOLDER_UUID = '00000000-0000-4000-8000-000000000000';

const blank = (value) => value === undefined || value === null || String(value).trim() === '';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isUuid = (value) => UUID.test(String(value || '').trim());

// ------------------------------------------------------------------ erros
// Mensagens de escrita: o servidor já devolve texto claro; aqui só se explica de quem foi a recusa (portal x iFood).
export function describeWriteError(result) {
  const detail = result?.data?.detail;
  if (!result || result.status === 0 || result.status === 401) return describeError(result);
  if (result.status === 403 && !detail?.code) return describeError(result);
  if (detail && typeof detail === 'object') {
    const code = detail.upstreamCode ? `, código ${detail.upstreamCode}` : '';
    const http = detail.upstreamStatus ? `HTTP ${detail.upstreamStatus}` : '';
    if (detail.code === 'not_allowed') return `Operação bloqueada pelo portal: ${detail.message}`;
    if (detail.code === 'validation') {
      const fields = Object.entries(detail.fields || {}).map(([field, text]) => `${field}: ${text}`).join(' · ');
      return `Dados recusados pelo portal antes de chegar ao iFood — ${fields || detail.message}`;
    }
    if (detail.code === 'rejected') return `O iFood recusou os dados (${http}${code}): ${detail.message}`;
    if (detail.code === 'conflict') return `Conflito no iFood (${http || 'HTTP 409'}${code}): ${detail.message}`;
    if (detail.code === 'not_found') return `Não encontrado no iFood (${http || 'HTTP 404'}${code}): ${detail.message}`;
  }
  return describeError(result);
}

export function describeHandled(handled) {
  if (!handled) return '';
  if (handled.kind === 'accepted') return `O iFood aceitou a requisição (HTTP ${handled.httpStatus}) — nenhum erro foi devolvido.`;
  const code = handled.upstreamCode ? `, código ${handled.upstreamCode}` : '';
  return `O iFood respondeu HTTP ${handled.httpStatus}${code}: ${handled.message}. O portal tratou o erro (tipo ${handled.kind}) e mostrou esta mensagem.`;
}

// Conferência por leitura posterior. O iFood responder 200 só quer dizer "aceitei": a alteração precisa aparecer numa leitura
// seguinte (até 2 s). Os cinco fatos ficam separados: aceita · confirmada · tempo de propagação · limite · contextos aplicáveis.
const listText = (list) => (list || []).join(', ');
const acceptedText = (v) => (v?.accepted ? `Requisição aceita pelo iFood (HTTP ${v.accepted.httpStatus ?? '—'}${v.accepted.durationMs != null ? `, ${v.accepted.durationMs} ms` : ''}). ` : '');

export function verdictOf(v) {
  if (!v) return null;
  if (v.verdict) return v.verdict;                                                     // formato atual
  if (v.matched === true) return v.withinBudget ? 'confirmed_within_limit' : 'confirmed_over_limit';
  if (v.matched === false) return 'not_confirmed';
  return 'unreadable';
}

export const VERDICT_LABEL = {
  confirmed_within_limit: 'confirmada dentro do limite', confirmed_over_limit: 'confirmada FORA do limite', not_confirmed: 'não confirmada',
  not_verifiable: 'nada a conferir', not_verified: 'sem conferência', unreadable: 'leitura falhou',
};

export function verificationText(verification) {
  if (!verification) return '';
  const v = verification;
  const limit = `${(v.limitMs ?? 2000) / 1000} s`;
  const reads = `${v.attempts} leitura(s)`;
  const extras = [
    v.notes?.length ? ` ${v.notes.join(' ')}` : '',
    v.contexts?.notApplicable?.length ? ` Contextos fora do catálogo (não conferidos): ${listText(v.contexts.notApplicable)}.` : '',
  ].join('');
  switch (verdictOf(v)) {
    case 'confirmed_within_limit':
      return `${acceptedText(v)}Confirmado por leitura posterior em ${v.propagationMs ?? v.elapsedMs} ms (${reads}) — dentro do limite de ${limit}.${extras}`;
    case 'confirmed_over_limit':
      return `${acceptedText(v)}Confirmado por leitura posterior só aos ${v.propagationMs ?? v.elapsedMs} ms — FORA do limite de ${limit}.${extras}`;
    case 'not_confirmed': {
      const diff = v.differences?.length ? ` Diferenças: ${v.differences.join(', ')}.` : '';
      const late = v.lateRead ? ' Uma leitura de diagnóstico, feita depois da janela, também não confirmou.' : '';
      return `${acceptedText(v)}NÃO confirmado: em ${reads} ao longo de ${v.windowMs ?? v.elapsedMs} ms (janela de ${limit}) o iFood não devolveu o valor pedido.${diff}${late}${extras}`;
    }
    case 'not_verifiable':
      return `${acceptedText(v)}Nada a conferir: nenhum dos contextos pedidos pertence ao catálogo (contextos do catálogo: ${listText(v.contexts?.catalogContexts) || '—'}).`;
    case 'not_verified':
      return `${acceptedText(v)}Sem conferência por leitura: informe o item do adicional para o portal poder confirmar.`;
    default:
      return `${acceptedText(v)}Não foi possível conferir no iFood (${v.error || 'erro de leitura'}).`;
  }
}

// As mesmas cinco informações, uma por linha, para o cartão de resultado e para o vídeo.
export function verificationRows(verification) {
  if (!verification) return [];
  const v = verification;
  const verdict = verdictOf(v);
  const limit = `${(v.limitMs ?? 2000) / 1000} s`;
  const confirmed = verdict === 'confirmed_within_limit' || verdict === 'confirmed_over_limit';
  const accepted = v.accepted
    ? { value: v.accepted.ok === false ? 'Não — o iFood recusou' : `Sim — HTTP ${v.accepted.httpStatus ?? '—'}${v.accepted.durationMs != null ? ` em ${v.accepted.durationMs} ms` : ''}`, tone: v.accepted.ok === false ? 'bad' : 'ok' }
    : { value: '—', tone: 'neutral' };
  const confirmedRow = { within: ['Sim, por leitura posterior', 'ok'], over: ['Sim, por leitura posterior', 'warn'] };
  const rows = [
    ['Requisição aceita pelo iFood', accepted.value, accepted.tone],
    ['Alteração confirmada por leitura posterior',
      confirmed ? confirmedRow[verdict === 'confirmed_within_limit' ? 'within' : 'over'][0]
        : verdict === 'not_confirmed' ? 'Não — as leituras não mostraram o valor pedido'
          : verdict === 'not_verifiable' ? 'Não aplicável — nenhum contexto pedido pertence ao catálogo'
            : verdict === 'not_verified' ? 'Não verificada — item do adicional não informado' : `Não foi possível ler (${v.error || 'erro de leitura'})`,
      confirmed ? 'ok' : verdict === 'not_confirmed' ? 'bad' : 'warn'],
    ['Tempo de propagação',
      confirmed ? `${v.propagationMs} ms (do fim da requisição até a leitura que confirmou; ${v.attempts} leitura(s) na janela)`
        : v.windowMs != null ? `Sem confirmação — janela observada: ${v.windowMs} ms em ${v.attempts} leitura(s)` : '—',
      confirmed ? 'neutral' : 'warn'],
    [`Limite de homologação (${limit})`,
      verdict === 'confirmed_within_limit' ? 'Atendido — confirmado dentro do limite'
        : verdict === 'confirmed_over_limit' ? 'NÃO atendido — confirmado só depois do limite'
          : verdict === 'not_confirmed' ? 'NÃO atendido — sem confirmação dentro do limite' : 'Não avaliado',
      verdict === 'confirmed_within_limit' ? 'ok' : verdict === 'confirmed_over_limit' || verdict === 'not_confirmed' ? 'bad' : 'neutral'],
  ];
  const ctx = v.contexts;
  if (ctx) {
    const catalog = ctx.catalogKnown ? `contextos do catálogo: ${listText(ctx.catalogContexts)}` : ctx.catalogKnown === false ? 'contextos do catálogo não puderam ser lidos' : '';
    const asked = ctx.requested?.length ? `pedidos ${listText(ctx.requested)}` : 'só a raiz do item foi alterada';
    const skipped = ctx.notApplicable?.length ? `; fora do catálogo e não conferidos: ${listText(ctx.notApplicable)}` : '';
    const inherit = ctx.catalogKnown === false && ctx.requested?.length ? ' — conferidos com herança da raiz (contexto sem modificador vale a raiz)' : '';
    rows.push(['Contextos efetivamente aplicáveis', `${asked}${catalog ? ` · ${catalog}` : ''}${skipped}${inherit}`, ctx.notApplicable?.length ? 'warn' : 'neutral']);
  }
  if (v.notes?.length) rows.push(['Atenção', v.notes.join(' '), 'warn']);
  return rows.map(([label, value, tone]) => ({ label, value, tone }));
}

// Contextos de venda que o catálogo selecionado tem (`GET catalogs` → context[]); null = desconhecido.
export function catalogContexts(catalogs, catalogId) {
  const pool = (catalogs || []).filter((c) => !catalogId || c.catalogId === catalogId);
  const found = new Set();
  for (const catalog of pool) for (const value of [].concat(catalog.context || catalog.catalogContext || [])) if (value) found.add(String(value).toUpperCase());
  return found.size ? [...found] : null;
}

// ------------------------------------------------------------------ data/hora do computador (exigência dos vídeos)
export function formatStamp(date = new Date(), timeZone) {
  const options = { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false };
  if (timeZone) options.timeZone = timeZone;
  return new Intl.DateTimeFormat('pt-BR', options).format(date).replace(',', '');
}

// ------------------------------------------------------------------ formulários -> corpos
const priceOf = (value) => (blank(value) ? undefined : String(value).trim());

export function emptyContexts() {
  return Object.fromEntries(CONTEXTS.map(([id]) => [id, { price: '', status: '' }]));
}

export function contextEntries(contexts = {}, fields = ['price', 'status']) {
  const out = [];
  for (const [id] of CONTEXTS) {
    const row = contexts[id] || {};
    const entry = { context: id };
    for (const field of fields) if (!blank(row[field])) entry[field] = String(row[field]).trim();
    if (Object.keys(entry).length > 1) out.push(entry);
  }
  return out;
}

export function emptyGroup() {
  return { name: '', type: 'SPECIFICATION', min: '0', max: '1', options: [{ name: '', price: '0' }] };
}

export function emptyItemForm(categoryId = '') {
  return { categoryId, name: '', description: '', price: '', status: 'AVAILABLE', externalCode: '', contexts: emptyContexts(), groups: [] };
}

// Exemplos prontos para demonstração nos vídeos (valores fictícios).
export function exampleSimpleItem(categoryId = '') {
  return { ...emptyItemForm(categoryId), name: 'Hambúrguer Clássico (teste)', description: 'Pão, hambúrguer de 150 g e queijo.', price: '25,90' };
}

export function exampleItemWithGroups(categoryId = '') {
  return {
    ...exampleSimpleItem(categoryId), name: 'Hambúrguer com adicionais (teste)',
    groups: [
      { name: 'Ponto da carne', type: 'SPECIFICATION', min: '1', max: '1', options: [{ name: 'Mal passado', price: '0' }, { name: 'Ao ponto', price: '0' }, { name: 'Bem passado', price: '0' }] },
      { name: 'Adicionais', type: 'INGREDIENTS', min: '0', max: '3', options: [{ name: 'Bacon', price: '4,50' }, { name: 'Queijo extra', price: '3,00' }, { name: 'Ovo', price: '2,50' }] },
    ],
  };
}

export function buildItemBody(form) {
  const body = { categoryId: form.categoryId, name: form.name, price: priceOf(form.price) ?? '', status: form.status || 'AVAILABLE' };
  if (!blank(form.description)) body.description = form.description;
  if (!blank(form.externalCode)) body.externalCode = form.externalCode.trim();
  const contexts = contextEntries(form.contexts);
  if (contexts.length) body.contexts = contexts;
  const groups = (form.groups || []).map((group) => {
    const out = { name: group.name, type: group.type || 'SPECIFICATION' };
    if (!blank(group.min)) out.min = String(group.min).trim();
    if (!blank(group.max)) out.max = String(group.max).trim();
    out.options = (group.options || []).filter((o) => !blank(o.name) || !blank(o.price)).map((o) => ({ name: o.name, price: priceOf(o.price) ?? '' }));
    return out;
  });
  if (groups.length) body.optionGroups = groups;
  return body;
}

export function exampleLanguages() {
  return [
    { locale: 'pt-BR', name: 'Pão de açúcar (teste)', description: 'Pão doce com cobertura crocante.', price: '7,50' },
    { locale: 'es-CO', name: 'Pan de azúcar (prueba)', description: 'Pan dulce con cobertura crujiente.', price: '8,00' },
    { locale: 'en-US', name: 'Sugar bread (test)', description: 'Sweet bread with a crunchy topping.', price: '9,25' },
  ];
}

export function emptyLanguages() {
  return LOCALES.map(([locale]) => ({ locale, name: '', description: '', price: '' }));
}

export function buildLanguagesBody({ categoryId, externalCode, rows }) {
  const body = { categoryId, languages: (rows || []).filter((r) => !blank(r.name) || !blank(r.price)).map((r) => {
    const out = { locale: r.locale, name: r.name, price: priceOf(r.price) ?? '' };
    if (!blank(r.description)) out.description = r.description;
    return out;
  }) };
  if (!blank(externalCode)) body.externalCode = externalCode.trim();
  return body;
}

// `verify` = dica só para o portal CONFERIR depois (catálogo e, para adicionais, o item que o contém); o servidor não a envia ao iFood.
export function verifyHint({ catalogId, itemId } = {}) {
  const hint = {};
  if (!blank(catalogId)) hint.catalogId = String(catalogId);
  if (!blank(itemId)) hint.itemId = String(itemId);
  return Object.keys(hint).length ? hint : null;
}

export function buildPriceBody({ price, contexts, verify }) {
  const body = {};
  if (!blank(price)) body.price = String(price).trim();
  const entries = contextEntries(contexts, ['price']);
  if (entries.length) body.contexts = entries;
  const hint = verifyHint(verify);
  if (hint) body.verify = hint;
  return body;
}

export function buildStatusBody({ status, contexts, verify }) {
  const body = {};
  if (!blank(status)) body.status = status;
  const entries = contextEntries(contexts, ['status']);
  if (entries.length) body.contexts = entries;
  const hint = verifyHint(verify);
  if (hint) body.verify = hint;
  return body;
}

export function buildCategoryBody({ name, index, status }, { partial = false } = {}) {
  const body = {};
  if (!partial || !blank(name)) body.name = name;
  if (!blank(index)) body.index = String(index).trim();
  if (!partial || !blank(status)) body.status = status || 'AVAILABLE';
  return body;
}

// ------------------------------------------------------------------ lotes (preço/status de 100+ itens)
const STATUS_ALIASES = { available: 'AVAILABLE', unavailable: 'UNAVAILABLE', ativo: 'AVAILABLE', disponivel: 'AVAILABLE', disponível: 'AVAILABLE', pausado: 'UNAVAILABLE', indisponivel: 'UNAVAILABLE', indisponível: 'UNAVAILABLE' };

// Cada linha: `identificador;valor` (separador `;` ou tab, porque o preço usa vírgula). Identificador = productId (UUID) ou código externo.
export function parseBatchLines(text, kind) {
  const entries = [];
  const errors = [];
  String(text || '').split(/\r?\n/).forEach((raw, index) => {
    const line = raw.trim();
    if (!line) return;
    const parts = line.split(/[;\t]/).map((p) => p.trim());
    const [key, value] = parts;
    if (parts.length < 2 || !key || !value) { errors.push({ line: index + 1, message: 'Use "identificador;valor".' }); return; }
    const entry = isUuid(key) ? { productId: key } : { externalCode: key };
    if (kind === 'price') {
      entry.price = value;
    } else {
      const status = STATUS_ALIASES[value.toLowerCase()];
      if (!status) { errors.push({ line: index + 1, message: 'Status deve ser AVAILABLE/UNAVAILABLE (ou ativo/pausado).' }); return; }
      entry.status = status;
    }
    entries.push(entry);
  });
  if (entries.length > LIMITS.batch) errors.push({ line: 0, message: `No máximo ${LIMITS.batch} linhas por lote (há ${entries.length}).` });
  return { entries, errors };
}

export function buildBatchBody({ text, kind, catalogContext, includeOptions }) {
  const { entries, errors } = parseBatchLines(text, kind);
  const resources = includeOptions ? ['ITEM', 'OPTION'] : ['ITEM'];
  const body = { entries: entries.map((e) => ({ ...e, resources })) };
  if (!blank(catalogContext)) body.catalogContext = catalogContext;
  return { body, errors, count: entries.length };
}

// Preenche o texto do lote a partir dos itens carregados do catálogo (até 500). `percent` ajusta o preço atual.
export function batchTextFromItems(items = [], kind, { percent = 0, status = 'UNAVAILABLE' } = {}) {
  return items.filter((i) => i.productId).slice(0, LIMITS.batch).map((item) => {
    if (kind === 'status') return `${item.productId};${status}`;
    const base = typeof item.price === 'number' ? item.price : 0;
    const next = Math.max(0.01, Math.round(base * (1 + Number(percent || 0) / 100) * 100) / 100);
    return `${item.productId};${next.toFixed(2).replace('.', ',')}`;
  }).join('\n');
}

// ------------------------------------------------------------------ Merchant: pausas e horários
// `datetime-local` entrega "2026-12-02T14:30" no fuso do computador; o iFood recebe ISO 8601 em UTC, sem milissegundos.
export function toIsoUtc(localValue) {
  if (blank(localValue)) return '';
  const date = new Date(localValue);
  return Number.isNaN(date.getTime()) ? '' : date.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function localInputValue(date) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function buildInterruptionBody({ description, start, end }) {
  return { description, start: toIsoUtc(start), end: toIsoUtc(end) };
}

// "09:00-14:00, 18:00-23:00" -> turnos {start, duration em minutos}. Turno que passa da meia-noite deve ser dividido em dois.
export function parseShifts(text) {
  const shifts = [];
  const errors = [];
  for (const part of String(text || '').split(/[,;]/).map((p) => p.trim()).filter(Boolean)) {
    const match = /^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$/.exec(part);
    if (!match) { errors.push(`"${part}": use o formato 09:00-14:00.`); continue; }
    const [h1, m1, h2, m2] = match.slice(1).map(Number);
    if (h1 > 23 || h2 > 24 || m1 > 59 || m2 > 59) { errors.push(`"${part}": horário inválido.`); continue; }
    const begin = h1 * 60 + m1;
    const finish = h2 * 60 + m2;
    if (finish <= begin) { errors.push(`"${part}": o turno não pode passar da meia-noite — crie dois turnos.`); continue; }
    shifts.push({ start: `${String(h1).padStart(2, '0')}:${String(m1).padStart(2, '0')}:00`, duration: finish - begin });
  }
  return { shifts, errors };
}

export function shiftsToText(shifts = []) {
  return shifts.map((s) => {
    const [h, m] = String(s.start || '00:00:00').split(':').map(Number);
    const end = h * 60 + m + Number(s.duration || 0);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(h)}:${pad(m)}-${pad(Math.floor(end / 60))}:${pad(end % 60)}`;
  }).join(', ');
}

export function openingHoursToText(openingHours) {
  const out = Object.fromEntries(WEEK_DAYS.map(([id]) => [id, []]));
  for (const shift of openingHours?.shifts || []) if (out[shift.dayOfWeek]) out[shift.dayOfWeek].push(shift);
  return Object.fromEntries(WEEK_DAYS.map(([id]) => [id, shiftsToText(out[id])]));
}

export function buildOpeningHoursBody(textByDay) {
  const shifts = [];
  const errors = [];
  for (const [day, label] of WEEK_DAYS) {
    const parsed = parseShifts(textByDay?.[day]);
    parsed.errors.forEach((message) => errors.push(`${label}: ${message}`));
    parsed.shifts.forEach((s) => shifts.push({ dayOfWeek: day, ...s }));
  }
  return { body: { shifts }, errors };
}

// ------------------------------------------------------------------ o que o portal "lembra" da sessão (para os seletores)
export function knownFromResult(kind, data) {
  if (!data) return {};
  if (kind === 'category.create' && data.sent?.id) {
    return { categories: [{ id: data.sent.id, name: data.sent.name, status: data.sent.status, items: 0 }] };
  }
  const itemOf = (payload, ids) => ({
    id: ids.itemId, productId: ids.productId, externalCode: ids.externalCode, name: ids.name || payload?.products?.[0]?.name, price: payload?.item?.price?.value ?? null,
    categoryId: payload?.item?.categoryId, optionGroups: (ids.optionGroups || []).map((g) => ({ id: g.id, name: g.name, options: g.options || [] })),
  });
  if (kind === 'item.upsert' && data.ids) return { items: [itemOf(data.sent, data.ids)] };
  if (kind === 'item.languages') return { items: (data.languages || []).filter((l) => l.ids).map((l) => itemOf(l.sent, l.ids)) };
  return {};
}

export function mergeKnown(current, found) {
  const merge = (list = [], extra = []) => {
    const map = new Map(list.map((entry) => [entry.id, entry]));
    for (const entry of extra) map.set(entry.id, { ...map.get(entry.id), ...entry });
    return [...map.values()];
  };
  return { categories: merge(current.categories, found.categories), items: merge(current.items, found.items) };
}

// Estado do lote a partir de `GET /batch/{batchId}`. O contrato oficial devolve `batchStatus`
// (COMPLETED | PROCESSING | NONEXISTENT_BATCH | WRONG_BATCH_SIZE) e `results[{resourceId, result, failureReason}]`.
export function batchState(data) {
  const raw = String(data?.batchStatus ?? data?.status ?? data?.state ?? '').toUpperCase();
  const results = Array.isArray(data?.results) ? data.results : [];
  const failures = results.filter((r) => r?.failureReason || /FAIL|ERROR/i.test(String(r?.result ?? ''))).length;
  const base = { total: results.length, failures, raw };
  if (/NONEXISTENT/.test(raw)) return { ...base, done: true, ok: false, label: 'lote inexistente (confira o batchId)' };
  if (/WRONG_BATCH/.test(raw)) return { ...base, done: true, ok: false, label: 'tamanho de lote inválido' };
  if (/FAIL|ERROR/.test(raw)) return { ...base, done: true, ok: false, label: 'lote com erro' };
  if (/COMPLET|DONE|FINISH|SUCCESS/.test(raw)) {
    return { ...base, done: true, ok: failures === 0, label: failures ? `concluído com ${failures} falha(s) em ${results.length}` : `concluído (${results.length} resultado(s))` };
  }
  return { ...base, done: false, ok: true, label: raw ? 'em processamento' : 'em andamento' };
}

// Resumo legível do `GET items/{id}/flat` (nome, preço, status, contextos, grupos com limites e opções com preço).
export function summarizeFlat(flat) {
  if (!flat || typeof flat !== 'object' || !flat.item) return null;
  const products = new Map((flat.products || []).map((p) => [String(p.id), p]));
  const options = new Map((flat.options || []).map((o) => [String(o.id), o]));
  const product = products.get(String(flat.item.productId)) || {};
  const relation = new Map((product.optionGroups || []).map((g) => [String(g.id), g]));
  const value = (price) => (price && typeof price.value === 'number' ? price.value : null);
  return {
    id: flat.item.id, name: product.name || flat.item.name || null, description: product.description || null, externalCode: flat.item.externalCode || null,
    price: value(flat.item.price), status: flat.item.status || null,
    contexts: (flat.item.contextModifiers || []).map((m) => ({ context: m.catalogContext, price: value(m.price), status: m.status || null })),
    groups: (flat.optionGroups || []).map((g) => ({
      id: g.id, name: g.name, min: g.min ?? relation.get(String(g.id))?.min ?? null, max: g.max ?? relation.get(String(g.id))?.max ?? null,
      options: (g.optionIds || []).map((id) => {
        const option = options.get(String(id)) || {};
        return { id, name: products.get(String(option.productId))?.name || null, price: value(option.price), status: option.status || null };
      }),
    })),
  };
}

// ------------------------------------------------------------------ registro de operações (evidência dos vídeos)
function summarizeOk(data) {
  if (data?.handled) return describeHandled(data.handled);
  if (data?.verification) return verificationText(data.verification);
  if (data?.languages) return data.languages.map((l) => `${l.locale}: ${verificationText(l.verification)}`).join(' | ');
  if (data?.batchId) return `Lote ${data.batchId} aceito pelo iFood (${data.entries} registro(s)); acompanhe o andamento.`;
  return 'Executado no iFood.';
}

export function makeLogEntry({ title, result, preview, now = new Date(), timeZone }) {
  const ok = Boolean(result?.ok);
  const data = result?.data || {};
  const detail = data.detail && typeof data.detail === 'object' ? data.detail : null;
  const operation = ok ? (data.operation || data.languages?.[0]?.operation || null) : (detail?.operation || null);
  return {
    id: `${now.getTime()}-${Math.random().toString(36).slice(2, 7)}`,
    at: formatStamp(now, timeZone), iso: now.toISOString(), title, ok,
    httpStatus: result?.status ?? 0,
    kind: ok ? (data.handled ? `tratado:${data.handled.kind}` : 'ok') : (detail?.code || (result?.status === 0 ? 'network' : 'error')),
    message: ok ? summarizeOk(data) : describeWriteError(result),
    upstreamStatus: operation?.upstreamStatus ?? detail?.upstreamStatus ?? null,
    upstreamCode: operation?.upstreamCode ?? detail?.upstreamCode ?? null,
    durationMs: operation?.durationMs ?? null, opId: operation?.opId ?? null,
    verification: ok ? (data.verification || null) : null,
    fields: detail?.fields || null,
    request: preview ?? null,
    response: ok ? data : detail,
  };
}

export function buildEvidenceDocument({ merchantId, merchantName, guard, entries, now = new Date(), timeZone }) {
  return {
    documento: 'Evidências da homologação do Catalog do iFood', geradoEm: formatStamp(now, timeZone), geradoEmIso: now.toISOString(),
    loja: { id: merchantId, nome: merchantName || null }, ambiente: guard?.stage || null,
    operacoes: [...entries].reverse().map((e) => ({
      horario: e.at, operacao: e.title, resultado: e.ok ? 'sucesso' : 'erro', tipo: e.kind, httpPortal: e.httpStatus, httpIfood: e.upstreamStatus,
      codigoIfood: e.upstreamCode, duracaoMs: e.durationMs, mensagem: e.message, conferencia: e.verification, idAuditoria: e.opId, enviado: e.request, resposta: e.response,
    })),
  };
}

export function evidenceFileName(now = new Date()) {
  const pad = (n) => String(n).padStart(2, '0');
  return `evidencias-homologacao-ifood-${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.json`;
}

export const priceLabel = (value) => formatPrice(typeof value === 'number' ? value : Number(String(value ?? '').replace(',', '.')));
