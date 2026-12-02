// Testes (node --test) da interface de homologação do Catalog: cliente HTTP (cabeçalho de confirmação), montagem dos corpos,
// lote, horários, erros, evidências e render dos formulários com dados fictícios. Sem rede, sem navegador. Rode: npm run test:js
process.env.TZ = 'America/Sao_Paulo';                                  // fuso fixo para os testes de data/hora

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import * as h from '../../src/utils/ifood-homologation.js';
import { DIAGNOSIS } from '../../src/utils/ifood-official.js';

const MERCHANT = '6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b';
const ITEM = 'aaaaaaaa-0000-4000-8000-000000000001';

function fakeFetch(responses = {}) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method, headers: options.headers || {}, body: options.body, credentials: options.credentials });
    const reply = responses[`${options.method} ${url}`] || { status: 200, json: {} };
    return { ok: reply.status < 400, status: reply.status, headers: { get: () => null }, json: async () => reply.json };
  };
  return calls;
}

// ------------------------------------------------------------------ cliente
test('escritas levam o cabeçalho de confirmação com o ID da loja; leituras não', async () => {
  const calls = fakeFetch();
  const api = h.homologationApi;
  await api.status(MERCHANT); await api.audit(20); await api.item(MERCHANT, ITEM); await api.batch(MERCHANT, 'b-1');
  await api.interruptions(MERCHANT); await api.openingHours(MERCHANT);
  assert.ok(calls.every((c) => !c.method || c.method === 'GET'));
  assert.ok(calls.every((c) => !(h.CONFIRM_HEADER in c.headers) && c.body === undefined && c.credentials === 'same-origin'));

  const before = calls.length;
  await api.createCategory(MERCHANT, 'cat/1', { name: 'X' });
  await api.updateCategory(MERCHANT, 'cat-1', 'c-1', { name: 'Y' });
  await api.upsertItem(MERCHANT, { name: 'I' }); await api.upsertLanguages(MERCHANT, { languages: [] });
  await api.itemPrice(MERCHANT, ITEM, { price: '1' }); await api.itemStatus(MERCHANT, ITEM, { status: 'UNAVAILABLE' });
  await api.optionPrice(MERCHANT, 'o-1', { price: '1' }); await api.optionStatus(MERCHANT, 'o-1', { status: 'AVAILABLE' });
  await api.batchUpdate(MERCHANT, 'price', { entries: [] }); await api.scenario(MERCHANT, 'invalid_json', {});
  await api.createInterruption(MERCHANT, {}); await api.deleteInterruption(MERCHANT, 'int-1'); await api.putOpeningHours(MERCHANT, { shifts: [] });
  const writes = calls.slice(before);
  assert.equal(writes.length, 13);
  assert.ok(writes.every((c) => c.headers[h.CONFIRM_HEADER] === MERCHANT && c.url.startsWith(`/api/ifood/official/homologation/merchants/${MERCHANT}/`)));
  assert.deepEqual(writes.map((c) => c.method), ['POST', 'PATCH', 'PUT', 'POST', 'PATCH', 'PATCH', 'PATCH', 'PATCH', 'POST', 'POST', 'POST', 'DELETE', 'PUT']);
  assert.equal(writes[0].url.includes('catalogs/cat%2F1/categories'), true);                                    // ids são codificados
  assert.equal(writes[11].body, undefined);                                                                     // DELETE sem corpo
  assert.deepEqual(JSON.parse(writes[0].body), { name: 'X' });
  assert.ok(!JSON.stringify(calls).match(/accessToken|clientSecret|Bearer/i));
});

test('falha de rede vira resultado status 0 (nunca exceção)', async () => {
  globalThis.fetch = async () => { throw new Error('offline'); };
  const result = await h.homologationApi.status(MERCHANT);
  assert.deepEqual([result.ok, result.status], [false, 0]);
});

// ------------------------------------------------------------------ erros e mensagens
test('mensagens de escrita separam portal x iFood e mostram código/HTTP', () => {
  const res = (status, detail) => ({ status, data: { detail } });
  assert.match(h.describeWriteError(res(403, { code: 'not_allowed', message: 'Produção bloqueada.' })), /bloqueada pelo portal: Produção/);
  const validation = h.describeWriteError(res(422, { code: 'validation', message: 'x', fields: { name: 'Máximo de 100 caracteres (tem 101).', price: 'O preço deve ser maior que zero.' } }));
  assert.match(validation, /antes de chegar ao iFood/); assert.match(validation, /name: Máximo de 100/); assert.match(validation, /price: O preço/);
  assert.match(h.describeWriteError(res(422, { code: 'rejected', message: 'Preço inválido', upstreamStatus: 400, upstreamCode: 'BadRequest' })), /recusou os dados \(HTTP 400, código BadRequest\): Preço inválido/);
  assert.match(h.describeWriteError(res(409, { code: 'conflict', message: 'Pausa sobreposta', upstreamStatus: 409, upstreamCode: 'InterruptionOverlap' })), /Conflito no iFood \(HTTP 409, código InterruptionOverlap\)/);
  assert.match(h.describeWriteError(res(404, { code: 'not_found', message: 'Item não encontrado', upstreamStatus: 404 })), /Não encontrado no iFood \(HTTP 404\)/);
  assert.match(h.describeWriteError({ status: 401 }), /sessão expirou/);
  assert.match(h.describeWriteError({ status: 403, data: { detail: 'x' } }), /administradores/);
  assert.match(h.describeWriteError({ status: 0 }), /Sem conexão/);
  assert.match(h.describeWriteError(res(429, { code: 'rate_limited', message: 'm', retryAfter: 3 })), /limitou/);
});

test('cenário tratado e conferência de propagação em texto claro', () => {
  assert.match(h.describeHandled({ kind: 'not_found', httpStatus: 404, upstreamCode: 'NotFound', message: 'Item não encontrado' }), /HTTP 404, código NotFound: Item não encontrado/);
  assert.match(h.describeHandled({ kind: 'accepted', httpStatus: 200 }), /aceitou/);
  // formato antigo (sem `verdict`) continua legível
  assert.match(h.verificationText({ matched: true, elapsedMs: 800, attempts: 3, withinBudget: true }), /Confirmado por leitura posterior em 800 ms .* dentro do limite de 2 s/);
  assert.match(h.verificationText({ matched: true, elapsedMs: 2600, attempts: 6, withinBudget: false }), /só aos 2600 ms — FORA do limite/);
  assert.match(h.verificationText({ matched: false, elapsedMs: 1822, attempts: 5, differences: ['root.price'] }), /NÃO confirmado.*root\.price/);
  assert.match(h.verificationText({ matched: null, error: 'not_found' }), /Não foi possível conferir/);
  assert.equal(h.verificationText(null), '');
});

// Respostas de verificação no formato que o backend devolve (campos de `verification`).
const ACCEPTED = { ok: true, httpStatus: 200, durationMs: 42 };
const REPORTED_CONFIRMED = { accepted: ACCEPTED, verdict: 'confirmed_within_limit', confirmed: true, matched: true, withinLimit: true, limitMs: 2000, propagationMs: 310, windowMs: 310,
  elapsedMs: 310, attempts: 1, readings: 1, lateRead: false, notes: [], differences: [], error: null,
  contexts: { requested: ['DEFAULT', 'WHITELABEL', 'INDOOR'], catalogKnown: true, catalogContexts: ['DEFAULT'], checked: ['DEFAULT'], notApplicable: ['WHITELABEL', 'INDOOR'] },
  attemptsLog: [{ attempt: 1, startMs: 0, atMs: 310, readMs: 310, afterWindow: false, ok: true, matched: true }] };
const REPORTED_UNCONFIRMED = { accepted: ACCEPTED, verdict: 'not_confirmed', confirmed: false, matched: false, withinLimit: false, limitMs: 2000, propagationMs: null, windowMs: 1822,
  elapsedMs: 2266, attempts: 5, readings: 6, lateRead: true, notes: [], differences: ['root.status'], error: null,
  contexts: { requested: [], catalogKnown: null, catalogContexts: [], checked: [], notApplicable: [] }, attemptsLog: [] };

test('conferência: 1822 ms nunca é chamado de "fora do limite" e cada fato tem a sua linha', () => {
  const confirmed = h.verificationText(REPORTED_CONFIRMED);
  assert.match(confirmed, /Requisição aceita pelo iFood \(HTTP 200, 42 ms\)\. Confirmado por leitura posterior em 310 ms \(1 leitura\(s\)\) — dentro do limite de 2 s\./);
  assert.match(confirmed, /Contextos fora do catálogo \(não conferidos\): WHITELABEL, INDOOR\./);
  const unconfirmed = h.verificationText(REPORTED_UNCONFIRMED);
  assert.match(unconfirmed, /NÃO confirmado: em 5 leitura\(s\) ao longo de 1822 ms \(janela de 2 s\)/);
  assert.ok(!/FORA do limite|fora do limite|ultrapass/i.test(unconfirmed), unconfirmed);                         // 1822 < 2000: não "passou" do limite
  assert.match(unconfirmed, /Diferenças: root\.status\./); assert.match(unconfirmed, /leitura de diagnóstico, feita depois da janela, também não confirmou/);
  const over = h.verificationText({ ...REPORTED_CONFIRMED, verdict: 'confirmed_over_limit', withinLimit: false, propagationMs: 2400 });
  assert.match(over, /só aos 2400 ms — FORA do limite de 2 s/);
  assert.match(h.verificationText({ accepted: ACCEPTED, verdict: 'not_verified', reason: 'item_not_informed' }), /Sem conferência por leitura: informe o item do adicional/);
  assert.match(h.verificationText({ accepted: ACCEPTED, verdict: 'not_verifiable', contexts: { catalogContexts: ['DEFAULT'] } }), /Nada a conferir.*DEFAULT/);
  assert.match(h.verificationText({ accepted: ACCEPTED, verdict: 'unreadable', error: 'not_found' }), /Requisição aceita.*Não foi possível conferir.*not_found/);
  assert.match(h.verificationText({ ...REPORTED_CONFIRMED, notes: ['O contexto DEFAULT mantém status próprio (UNAVAILABLE) e não acompanhou a raiz (AVAILABLE).'] }), /DEFAULT mantém status próprio/);
});

test('conferência em linhas: aceita, confirmada, tempo, limite e contextos aplicáveis', () => {
  const rows = Object.fromEntries(h.verificationRows(REPORTED_CONFIRMED).map((r) => [r.label, r]));
  assert.deepEqual(Object.keys(rows), ['Requisição aceita pelo iFood', 'Alteração confirmada por leitura posterior', 'Tempo de propagação', 'Limite de homologação (2 s)', 'Contextos efetivamente aplicáveis']);
  assert.match(rows['Requisição aceita pelo iFood'].value, /Sim — HTTP 200 em 42 ms/);
  assert.equal(rows['Alteração confirmada por leitura posterior'].tone, 'ok');
  assert.match(rows['Tempo de propagação'].value, /^310 ms \(do fim da requisição/);
  assert.equal(rows['Limite de homologação (2 s)'].value, 'Atendido — confirmado dentro do limite');
  assert.match(rows['Contextos efetivamente aplicáveis'].value, /contextos do catálogo: DEFAULT; fora do catálogo e não conferidos: WHITELABEL, INDOOR/);

  const bad = Object.fromEntries(h.verificationRows(REPORTED_UNCONFIRMED).map((r) => [r.label, r]));
  assert.match(bad['Alteração confirmada por leitura posterior'].value, /^Não — as leituras não mostraram/); assert.equal(bad['Alteração confirmada por leitura posterior'].tone, 'bad');
  assert.equal(bad['Tempo de propagação'].value, 'Sem confirmação — janela observada: 1822 ms em 5 leitura(s)');
  assert.equal(bad['Limite de homologação (2 s)'].value, 'NÃO atendido — sem confirmação dentro do limite');
  assert.match(bad['Contextos efetivamente aplicáveis'].value, /só a raiz do item foi alterada/);

  const late = Object.fromEntries(h.verificationRows({ ...REPORTED_CONFIRMED, verdict: 'confirmed_over_limit', propagationMs: 2400 }).map((r) => [r.label, r]));
  assert.equal(late['Limite de homologação (2 s)'].value, 'NÃO atendido — confirmado só depois do limite'); assert.equal(late['Limite de homologação (2 s)'].tone, 'bad');
  const unknown = h.verificationRows({ ...REPORTED_CONFIRMED, contexts: { requested: ['INDOOR'], catalogKnown: false, notApplicable: [] } }).at(-1);
  assert.match(unknown.value, /não puderam ser lidos.*herança da raiz/);
  assert.deepEqual(h.verificationRows(null), []);
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(JSON.stringify(h.verificationRows(REPORTED_UNCONFIRMED))));
});

test('dica de conferência e contextos do catálogo (nunca vão ao iFood: o servidor só as usa para conferir)', () => {
  assert.equal(h.verifyHint({}), null); assert.equal(h.verifyHint({ catalogId: '', itemId: ' ' }), null);
  assert.deepEqual(h.verifyHint({ catalogId: 'cat-1', itemId: ITEM }), { catalogId: 'cat-1', itemId: ITEM });
  assert.deepEqual(h.buildStatusBody({ status: 'UNAVAILABLE', contexts: h.emptyContexts(), verify: { catalogId: 'cat-1' } }), { status: 'UNAVAILABLE', verify: { catalogId: 'cat-1' } });
  assert.deepEqual(h.buildPriceBody({ price: '9', contexts: h.emptyContexts(), verify: { catalogId: 'cat-1', itemId: ITEM } }), { price: '9', verify: { catalogId: 'cat-1', itemId: ITEM } });
  const catalogs = [{ catalogId: 'a', context: ['DEFAULT'] }, { catalogId: 'b', context: ['INDOOR', 'WHITELABEL'] }, { catalogId: 'c', catalogContext: 'default' }];
  assert.deepEqual(h.catalogContexts(catalogs, 'b'), ['INDOOR', 'WHITELABEL']);
  assert.deepEqual(h.catalogContexts(catalogs, 'a'), ['DEFAULT']);
  assert.deepEqual(h.catalogContexts(catalogs, ''), ['DEFAULT', 'INDOOR', 'WHITELABEL']);
  assert.equal(h.catalogContexts([], 'a'), null); assert.equal(h.catalogContexts(undefined, ''), null); assert.equal(h.catalogContexts([{ catalogId: 'z' }], 'z'), null);
  for (const verdict of ['confirmed_within_limit', 'confirmed_over_limit', 'not_confirmed', 'not_verifiable', 'not_verified', 'unreadable']) assert.ok(h.VERDICT_LABEL[verdict], verdict);
});

// ------------------------------------------------------------------ corpos
test('item simples: só envia o que foi preenchido', () => {
  const body = h.buildItemBody(h.exampleSimpleItem('cat-1'));
  assert.deepEqual(body, { categoryId: 'cat-1', name: 'Hambúrguer Clássico (teste)', price: '25,90', status: 'AVAILABLE', description: 'Pão, hambúrguer de 150 g e queijo.' });
  assert.equal('optionGroups' in body, false); assert.equal('contexts' in body, false); assert.equal('externalCode' in body, false);
});

test('item com dois grupos de adicionais, limites e preços', () => {
  const body = h.buildItemBody(h.exampleItemWithGroups('cat-1'));
  assert.equal(body.optionGroups.length, 2);
  assert.deepEqual(body.optionGroups.map((g) => [g.name, g.min, g.max, g.type]), [['Ponto da carne', '1', '1', 'SPECIFICATION'], ['Adicionais', '0', '3', 'INGREDIENTS']]);
  assert.deepEqual(body.optionGroups[1].options, [{ name: 'Bacon', price: '4,50' }, { name: 'Queijo extra', price: '3,00' }, { name: 'Ovo', price: '2,50' }]);
});

test('contextos: entram só os preenchidos e preservam o preço por canal', () => {
  const form = { ...h.emptyItemForm('c'), name: 'N', price: '10', externalCode: ' COD-1 ' };
  form.contexts.DEFAULT.price = '12,5'; form.contexts.INDOOR.status = 'UNAVAILABLE'; form.contexts.INDOOR.price = '15';
  const body = h.buildItemBody(form);
  assert.equal(body.externalCode, 'COD-1');
  assert.deepEqual(body.contexts, [{ context: 'DEFAULT', price: '12,5' }, { context: 'INDOOR', price: '15', status: 'UNAVAILABLE' }]);
  assert.deepEqual(h.buildPriceBody({ price: '', contexts: form.contexts }), { contexts: [{ context: 'DEFAULT', price: '12,5' }, { context: 'INDOOR', price: '15' }] });
  assert.deepEqual(h.buildStatusBody({ status: 'UNAVAILABLE', contexts: h.emptyContexts() }), { status: 'UNAVAILABLE' });
  assert.deepEqual(h.buildStatusBody({ status: '', contexts: form.contexts }), { contexts: [{ context: 'INDOOR', status: 'UNAVAILABLE' }] });
  assert.deepEqual(h.buildPriceBody({ price: '9', contexts: h.emptyContexts() }), { price: '9' });
});

test('categorias e idiomas', () => {
  assert.deepEqual(h.buildCategoryBody({ name: 'Lanches', index: '', status: 'AVAILABLE' }), { name: 'Lanches', status: 'AVAILABLE' });
  assert.deepEqual(h.buildCategoryBody({ name: '', index: '2', status: '' }, { partial: true }), { index: '2' });
  assert.deepEqual(h.buildCategoryBody({ name: 'Novo', index: '', status: 'UNAVAILABLE' }, { partial: true }), { name: 'Novo', status: 'UNAVAILABLE' });
  const rows = h.exampleLanguages();
  assert.deepEqual(rows.map((r) => r.locale), ['pt-BR', 'es-CO', 'en-US']);
  assert.equal(new Set(rows.map((r) => r.price)).size, 3);                                                       // preço próprio por idioma
  const body = h.buildLanguagesBody({ categoryId: 'c', externalCode: ' L-1 ', rows: [...rows, { locale: 'pt-BR', name: '', description: '', price: '' }] });
  assert.equal(body.languages.length, 3); assert.equal(body.externalCode, 'L-1');
  assert.match(body.languages[0].name, /Pão de açúcar/);                                                         // acentos preservados
});

// ------------------------------------------------------------------ lote
test('linhas do lote: UUID vira productId, o resto vira código externo; preço com vírgula', () => {
  const { entries, errors } = h.parseBatchLines(`SKU-1;25,90\n${ITEM};31.5\n\n  SKU-2 ;  10 `, 'price');
  assert.deepEqual(entries, [{ externalCode: 'SKU-1', price: '25,90' }, { productId: ITEM, price: '31.5' }, { externalCode: 'SKU-2', price: '10' }]);
  assert.deepEqual(errors, []);
  const status = h.parseBatchLines('A;ativo\nB;Pausado\nC;UNAVAILABLE\nD;talvez\nE', 'status');
  assert.deepEqual(status.entries.map((e) => e.status), ['AVAILABLE', 'UNAVAILABLE', 'UNAVAILABLE']);
  assert.deepEqual(status.errors.map((e) => e.line), [4, 5]);
});

test('lote: limite de 500, recursos e contexto', () => {
  const lines = Array.from({ length: 501 }, (_, i) => `SKU-${i};1,00`).join('\n');
  assert.match(h.parseBatchLines(lines, 'price').errors.at(-1).message, /No máximo 500/);
  const ok = h.buildBatchBody({ text: 'A;1,5\nB;2', kind: 'price', catalogContext: 'DEFAULT', includeOptions: true });
  assert.equal(ok.count, 2); assert.equal(ok.body.catalogContext, 'DEFAULT'); assert.deepEqual(ok.body.entries[0].resources, ['ITEM', 'OPTION']);
  assert.deepEqual(h.buildBatchBody({ text: 'A;1', kind: 'price', catalogContext: '' }).body.entries[0].resources, ['ITEM']);
  assert.equal('catalogContext' in h.buildBatchBody({ text: 'A;1', kind: 'price', catalogContext: '' }).body, false);
});

test('andamento do lote segue o contrato oficial (batchStatus + results)', () => {
  assert.deepEqual([h.batchState({ batchStatus: 'PROCESSING' }).done, h.batchState({ batchStatus: 'PROCESSING' }).ok], [false, true]);
  assert.match(h.batchState({ batchStatus: 'PROCESSING' }).label, /processamento/);
  const complete = h.batchState({ batchStatus: 'COMPLETED', results: [{ resourceId: 'a', result: 'SUCCESS' }, { resourceId: 'b', result: 'SUCCESS' }] });
  assert.deepEqual([complete.done, complete.ok, complete.total, complete.failures], [true, true, 2, 0]); assert.match(complete.label, /concluído \(2/);
  const partial = h.batchState({ batchStatus: 'COMPLETED', results: [{ resourceId: 'a', result: 'SUCCESS' }, { resourceId: 'b', result: 'FAILED', failureReason: 'PRODUCT_NOT_FOUND' }] });
  assert.deepEqual([partial.done, partial.ok, partial.failures], [true, false, 1]); assert.match(partial.label, /1 falha\(s\) em 2/);
  assert.deepEqual([h.batchState({ batchStatus: 'NONEXISTENT_BATCH' }).done, h.batchState({ batchStatus: 'NONEXISTENT_BATCH' }).ok], [true, false]);
  assert.match(h.batchState({ batchStatus: 'WRONG_BATCH_SIZE' }).label, /tamanho/);
  assert.equal(h.batchState({ status: 'DONE' }).done, true);                                                    // tolera o formato antigo
  assert.deepEqual([h.batchState(null).done, h.batchState({}).done], [false, false]);                          // sem estado = ainda consultando
});

test('preenchimento do lote a partir dos itens carregados', () => {
  const items = Array.from({ length: 120 }, (_, i) => ({ productId: `p${i}`, price: 10 }));
  items.push({ productId: '', price: 5 }, { productId: 'sem-preco', price: null });
  const prices = h.batchTextFromItems(items, 'price', { percent: 10 }).split('\n');
  assert.equal(prices.length, 121); assert.equal(prices[0], 'p0;11,00'); assert.equal(prices.at(-1), 'sem-preco;0,01');   // piso de 1 centavo
  assert.equal(h.batchTextFromItems(items, 'status', { status: 'AVAILABLE' }).split('\n')[3], 'p3;AVAILABLE');
  assert.equal(h.batchTextFromItems(Array.from({ length: 600 }, (_, i) => ({ productId: `p${i}`, price: 1 })), 'price').split('\n').length, 500);
});

// ------------------------------------------------------------------ Merchant
test('datas das interrupções saem em UTC sem milissegundos', () => {
  assert.equal(h.toIsoUtc('2026-12-02T14:30'), '2026-12-02T17:30:00Z');                                         // São Paulo = UTC-3
  assert.equal(h.toIsoUtc(''), ''); assert.equal(h.toIsoUtc('lixo'), '');
  assert.deepEqual(h.buildInterruptionBody({ description: 'Pausa', start: '2026-12-02T14:30', end: '2026-12-02T16:30' }), { description: 'Pausa', start: '2026-12-02T17:30:00Z', end: '2026-12-02T19:30:00Z' });
  assert.equal(h.localInputValue(new Date(2026, 11, 2, 9, 5)), '2026-12-02T09:05');
});

test('horários: turnos em texto <-> corpo do PUT, com erros claros', () => {
  assert.deepEqual(h.parseShifts('09:00-14:00, 18:30-23:00'), { shifts: [{ start: '09:00:00', duration: 300 }, { start: '18:30:00', duration: 270 }], errors: [] });
  assert.match(h.parseShifts('22:00-02:00').errors[0], /meia-noite/);
  assert.match(h.parseShifts('abc').errors[0], /formato 09:00-14:00/);
  assert.match(h.parseShifts('25:00-26:00').errors[0], /inválido/);
  assert.equal(h.shiftsToText([{ start: '09:00:00', duration: 300 }, { start: '18:30:00', duration: 270 }]), '09:00-14:00, 18:30-23:00');
  const text = h.openingHoursToText({ shifts: [{ dayOfWeek: 'MONDAY', start: '09:00:00', duration: 480 }, { dayOfWeek: 'MONDAY', start: '18:00:00', duration: 300 }, { dayOfWeek: 'SUNDAY', start: '10:00:00', duration: 60 }] });
  assert.equal(text.MONDAY, '09:00-17:00, 18:00-23:00'); assert.equal(text.TUESDAY, ''); assert.equal(text.SUNDAY, '10:00-11:00');
  const { body, errors } = h.buildOpeningHoursBody({ ...text, TUESDAY: '08:00-12:00' });
  assert.deepEqual(errors, []); assert.equal(body.shifts.length, 4);
  assert.deepEqual(body.shifts.find((s) => s.dayOfWeek === 'TUESDAY'), { dayOfWeek: 'TUESDAY', start: '08:00:00', duration: 240 });
  assert.match(h.buildOpeningHoursBody({ FRIDAY: '20:00-01:00' }).errors[0], /^Sexta:/);
  assert.deepEqual(h.buildOpeningHoursBody({}).body, { shifts: [] });
});

// ------------------------------------------------------------------ memória da sessão
test('o que o portal lembra: categorias e itens criados alimentam os seletores', () => {
  const category = h.knownFromResult('category.create', { sent: { id: 'c1', name: 'Lanches', status: 'AVAILABLE' } });
  assert.deepEqual(category.categories, [{ id: 'c1', name: 'Lanches', status: 'AVAILABLE', items: 0 }]);
  const item = h.knownFromResult('item.upsert', { ids: { itemId: 'i1', productId: 'p1', externalCode: 'X', name: 'Burger', optionGroups: [{ id: 'g1', name: 'Extras', options: [{ id: 'o1', name: 'Bacon' }] }] },
    sent: { item: { price: { value: 25.9 }, categoryId: 'c1' }, products: [{ name: 'Burger' }] } });
  assert.equal(item.items[0].optionGroups[0].options[0].id, 'o1'); assert.equal(item.items[0].price, 25.9);
  const langs = h.knownFromResult('item.languages', { languages: [{ ids: { itemId: 'a', productId: 'pa' }, sent: { item: {}, products: [{ name: 'A' }] } }, { ids: null }] });
  assert.equal(langs.items.length, 1);
  assert.deepEqual(h.knownFromResult('outro', {}), {}); assert.deepEqual(h.knownFromResult('item.upsert', null), {});
  const merged = h.mergeKnown({ categories: [{ id: 'c1', name: 'Antigo', items: 0 }] }, { categories: [{ id: 'c1', name: 'Novo', items: 3 }, { id: 'c2', name: 'Outra' }] });
  assert.deepEqual(merged.categories.map((c) => [c.id, c.name, c.items]), [['c1', 'Novo', 3], ['c2', 'Outra', undefined]]);
  assert.deepEqual(merged.items, []);
});

test('resumo da leitura do item (nome, contexto, grupos com limites e opções)', () => {
  const flat = { item: { id: 'i1', productId: 'p1', status: 'AVAILABLE', price: { value: 25.9 }, externalCode: 'X', contextModifiers: [{ catalogContext: 'INDOOR', status: 'UNAVAILABLE', price: { value: 30 } }] },
    products: [{ id: 'p1', name: 'Burger', optionGroups: [{ id: 'g1', min: 1, max: 2 }] }, { id: 'po', name: 'Bacon' }],
    optionGroups: [{ id: 'g1', name: 'Extras', optionIds: ['o1'] }], options: [{ id: 'o1', productId: 'po', status: 'AVAILABLE', price: { value: 4.5 } }] };
  const s = h.summarizeFlat(flat);
  assert.equal(s.name, 'Burger'); assert.equal(s.price, 25.9); assert.deepEqual(s.contexts, [{ context: 'INDOOR', price: 30, status: 'UNAVAILABLE' }]);
  assert.deepEqual([s.groups[0].min, s.groups[0].max, s.groups[0].options[0].name, s.groups[0].options[0].price], [1, 2, 'Bacon', 4.5]);
  assert.equal(h.summarizeFlat(null), null); assert.equal(h.summarizeFlat({}), null);
});

// ------------------------------------------------------------------ evidências
test('registro de operações: data/hora do computador, resultado e nenhum segredo', () => {
  const now = new Date('2026-12-02T17:31:05Z');
  assert.match(h.formatStamp(now, 'America/Sao_Paulo'), /^02\/12\/2026 14:31:05$/);
  const ok = h.makeLogEntry({ title: 'Criar categoria', preview: { name: 'X' }, now, timeZone: 'America/Sao_Paulo',
    result: { ok: true, status: 200, data: { operation: { opId: 'op1', upstreamStatus: 201, durationMs: 120 }, verification: { matched: true, elapsedMs: 400, attempts: 2, withinBudget: true }, sent: {} } } });
  assert.deepEqual([ok.ok, ok.at, ok.upstreamStatus, ok.durationMs, ok.opId, ok.kind], [true, '02/12/2026 14:31:05', 201, 120, 'op1', 'ok']);
  assert.match(ok.message, /Confirmado por leitura posterior em 400 ms/);
  const handled = h.makeLogEntry({ title: 'Cenário', now, result: { ok: true, status: 200, data: { handled: { kind: 'not_found', httpStatus: 404, upstreamCode: 'NotFound', message: 'x' }, operation: { upstreamStatus: 404 } } } });
  assert.equal(handled.kind, 'tratado:not_found'); assert.match(handled.message, /HTTP 404/);
  const bad = h.makeLogEntry({ title: 'Preço', now, result: { ok: false, status: 422, data: { detail: { code: 'validation', message: 'm', fields: { price: 'Informe o preço.' }, operation: { opId: 'op2' } } } } });
  assert.deepEqual([bad.ok, bad.kind, bad.fields, bad.opId], [false, 'validation', { price: 'Informe o preço.' }, 'op2']);
  assert.match(bad.message, /price: Informe o preço/);
  const offline = h.makeLogEntry({ title: 'x', now, result: { ok: false, status: 0, data: null } });
  assert.equal(offline.kind, 'network');
  const doc = h.buildEvidenceDocument({ merchantId: MERCHANT, merchantName: 'Loja Teste', guard: { stage: 'preview' }, entries: [bad, ok], now, timeZone: 'America/Sao_Paulo' });
  assert.equal(doc.loja.id, MERCHANT); assert.equal(doc.ambiente, 'preview'); assert.equal(doc.geradoEm, '02/12/2026 14:31:05');
  assert.deepEqual(doc.operacoes.map((o) => o.operacao), ['Criar categoria', 'Preço']);                          // ordem cronológica
  assert.ok(!/accessToken|clientSecret|Bearer|password/i.test(JSON.stringify(doc)));
  assert.match(h.evidenceFileName(new Date(2026, 11, 2, 14, 31, 5)), /^evidencias-homologacao-ifood-20261202-143105\.json$/);
});

test('cenários e vereditos cobrem tudo o que o backend devolve', () => {
  assert.deepEqual(h.SCENARIOS.map((s) => s.id), ['item_not_found', 'missing_fields', 'invalid_price', 'invalid_json', 'duplicate_external_code']);
  for (const verdict of ['has_items', 'ok', 'empty_catalog', 'no_categories', 'read_error', 'items_not_embedded', 'legacy_param_only', 'products_without_items']) assert.ok(DIAGNOSIS[verdict], verdict);
  assert.equal(DIAGNOSIS.read_error.tone, 'bad'); assert.equal(DIAGNOSIS.empty_catalog.tone, 'warn');
  assert.equal(h.isUuid(ITEM), true); assert.equal(h.isUuid('abc'), false);
});

// ------------------------------------------------------------------ render dos componentes
// O bundle fica dentro de node_modules e deixa react/react-dom como externos: assim o componente e o renderizador
// compartilham a MESMA instância do React (duas cópias deixam o dispatcher dos hooks nulo).
async function load(entry) {
  const base = resolve('node_modules/.ifood-homologation-tests');
  mkdirSync(base, { recursive: true });
  const dir = mkdtempSync(join(base, 'b-'));
  const out = join(dir, 'bundle.mjs');
  await build({ entryPoints: [resolve(entry)], bundle: true, format: 'esm', platform: 'node', outfile: out, jsx: 'automatic', logLevel: 'silent',
    loader: { '.jsx': 'jsx' }, external: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'],
    banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  return import(pathToFileURL(out).href);
}

test('formulários: botões de escrita ficam desabilitados sem permissão e habilitam com as travas abertas', async () => {
  const forms = await load('src/pages/IFoodHomologationForms.jsx');
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));
  const base = {
    merchantId: MERCHANT, merchantName: 'Loja Teste', catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT'] }], catalogId: 'cat-1',
    categories: [{ id: 'c1', name: 'Lanches', status: 'AVAILABLE', items: 2 }], items: [{ id: ITEM, name: 'Burger', externalCode: 'X', optionGroups: [{ id: 'g', name: 'Extras', options: [{ id: 'o1', name: 'Bacon' }] }] }],
    busy: false, ask() {}, record() {}, results: {}, describe: h.describeWriteError,
  };
  const closed = { ctx: { ...base, canWrite: false } };
  const open = { ctx: { ...base, canWrite: true } };
  const disabledSubmits = (markup) => (markup.match(/<button[^>]*type="submit"[^>]*>/g) || []);

  for (const [name, component] of [['categorias', forms.CategoriesTab], ['itens', forms.ItemsTab], ['idiomas', forms.LanguagesTab]]) {
    const locked = disabledSubmits(render(component, closed));
    assert.ok(locked.length > 0 && locked.every((tag) => /disabled/.test(tag)), `${name}: escrita deve estar desabilitada`);
  }
  const items = render(forms.ItemsTab, open);
  assert.match(items, /Exemplo: produto simples/); assert.match(items, /Exemplo: com 2 grupos de adicionais/); assert.match(items, /Lanches \(2 item/);
  assert.match(items, /Consultar item no iFood/);
  assert.ok(disabledSubmits(items).some((tag) => !/disabled/.test(tag)) || /Selecione/.test(items));          // sem categoria escolhida o envio segue travado pelo servidor
  const prices = render(forms.PriceStatusTab, open);
  for (const text of ['Alterar preço', 'Pausar \\(geral\\)', 'Reativar \\(geral\\)', 'Delivery \\(DEFAULT\\)', 'Cardápio digital \\(WHITELABEL\\)', 'Salão \\(INDOOR\\)', 'Adicional \\(opção de um grupo\\)']) assert.match(prices, new RegExp(text));
  assert.match(render(forms.LanguagesTab, open), /Português \(Brasil\) \(pt-BR\)/);
  assert.match(render(forms.LanguagesTab, open), /Español \(Colombia\) \(es-CO\)/);
  const batch = render(forms.BatchTab, open);
  assert.match(batch, /até 500 produtos/); assert.match(batch, /Preencher com os itens carregados/);
  const errors = render(forms.ErrorsTab, open);
  for (const s of h.SCENARIOS) assert.ok(errors.includes(s.label), s.label);
  assert.match(errors, /Título com 101 caracteres/); assert.match(errors, /Preço negativo/);
  const merchant = render(forms.MerchantTab, open);
  assert.match(merchant, /SUBSTITUI todos os horários/); assert.match(merchant, /Criar interrupção/); assert.match(merchant, /7 dias/);

  // contextos do catálogo: só DEFAULT -> WHITELABEL e INDOOR avisam "fora do catálogo" em cada grade de contexto
  const oneContext = { ctx: { ...open.ctx, catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT'] }] } };
  const warned = render(forms.PriceStatusTab, oneContext);
  assert.equal((warned.match(/fora do catálogo — não é conferido/g) || []).length, 8);                           // 2 contextos x 4 grades (preço/status de item e de adicional)
  assert.equal((render(forms.PriceStatusTab, { ctx: { ...open.ctx, catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT', 'WHITELABEL', 'INDOOR'] }] } }).match(/fora do catálogo/g) || []).length, 0);
  assert.equal((render(forms.PriceStatusTab, { ctx: { ...open.ctx, catalogs: [] } }).match(/fora do catálogo/g) || []).length, 0);        // catálogo desconhecido: nada é escondido
  // cartão de resultado com a conferência separada por fatos e as leituras de cada tentativa
  const verified = render(forms.ResultCard, { entry: h.makeLogEntry({ title: 'Pausar', preview: { status: 'UNAVAILABLE' }, result: { ok: true, status: 200,
    data: { operation: { opId: 'op9', upstreamStatus: 200, durationMs: 42 }, verification: { ...REPORTED_UNCONFIRMED, attemptsLog: [{ attempt: 1, atMs: 300, ok: true, matched: false, observed: { status: 'AVAILABLE', contextModifiers: [] } }] } } } }) });
  for (const label of ['Requisição aceita pelo iFood', 'Alteração confirmada por leitura posterior', 'Tempo de propagação', 'Limite de homologação \\(2 s\\)', 'Contextos efetivamente aplicáveis']) assert.match(verified, new RegExp(label));
  assert.match(verified, /Sem confirmação — janela observada: 1822 ms em 5 leitura/); assert.match(verified, /NÃO atendido — sem confirmação dentro do limite/);
  assert.match(verified, /Leituras de verificação \(1\)/); assert.match(verified, /&quot;status&quot;: &quot;AVAILABLE&quot;/);
  assert.ok(!/fora do limite/i.test(verified.replace(/NÃO atendido — sem confirmação dentro do limite/, '')), 'não deve chamar 1822 ms de fora do limite');
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(verified));
  const result = render(forms.ResultCard, { entry: h.makeLogEntry({ title: 'x', preview: { a: 1 }, result: { ok: false, status: 422, data: { detail: { code: 'validation', message: 'm', fields: { name: 'Máximo de 100 caracteres (tem 101).' } } } } }) });
  assert.match(result, /Não executado/); assert.match(result, /Máximo de 100 caracteres/);
  assert.equal(render(forms.ResultCard, { entry: null }), '');
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(items + prices + batch + errors + merchant + result));
});

test('painel: travas, diálogo de confirmação explícita e aba de registro', async () => {
  const panel = await load('src/pages/IFoodHomologationPanel.jsx');
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));

  const blocked = render(panel.GuardTab, { guard: { stage: 'production', writesEnabled: false, testMerchantConfigured: false, merchantIsTest: null, auditStorage: false, canWrite: false,
    blockers: ['Ambiente de produção do portal: escritas no iFood são proibidas.', 'IFOOD_WRITES_ENABLED está desligada neste ambiente.'] }, error: '', onRefresh() {} });
  assert.match(blocked, /Escritas bloqueadas/); assert.match(blocked, /produção do portal/); assert.match(blocked, /IFOOD_WRITES_ENABLED/); assert.match(blocked, /Roteiro sugerido/);
  const allowed = render(panel.GuardTab, { guard: { stage: 'preview', writesEnabled: true, testMerchantConfigured: true, testMerchantId: MERCHANT, merchantIsTest: true, auditStorage: true, canWrite: true, blockers: [] }, error: '', onRefresh() {} });
  assert.match(allowed, /Escritas liberadas somente para a loja de teste/); assert.ok(!/Escritas bloqueadas/.test(allowed));
  assert.match(render(panel.GuardTab, { guard: null, error: 'Falha', onRefresh() {} }), /Falha/);
  assert.match(render(panel.GuardTab, { guard: null, error: '', onRefresh() {} }), /Verificando/);

  const dialog = render(panel.ConfirmDialog, { spec: { title: 'Criar categoria', method: 'POST', endpoint: '/catalogs/{catalogId}/categories', preview: { name: 'Lanches' } },
    merchantName: 'Loja Teste', merchantId: MERCHANT, onConfirm() {}, onCancel() {} });
  assert.match(dialog, /role="dialog"/); assert.match(dialog, /Confirmar escrita no iFood/); assert.match(dialog, /Loja Teste/); assert.ok(dialog.includes(MERCHANT));
  assert.match(dialog, /Cancelar/); assert.match(dialog, /Confirmar e executar/); assert.match(dialog, /não tem desfazer/); assert.match(dialog, /Lanches/);

  const entry = h.makeLogEntry({ title: 'Criar categoria', result: { ok: true, status: 200, data: { operation: { opId: 'op1', upstreamStatus: 201, durationMs: 90 } } } });
  const log = render(panel.LogTab, { log: [entry], onClear() {}, onDownload() {} });
  assert.match(log, /Baixar evidências/); assert.match(log, /Criar categoria/); assert.match(log, /HTTP 201/); assert.ok(log.includes(entry.at));
  assert.match(render(panel.LogTab, { log: [], onClear() {}, onDownload() {} }), /Nenhuma operação executada ainda/);
});

test('página: diagnóstico "vazio x falha de leitura" e cartão de escrita refletem o modo real', async () => {
  const page = await load('src/pages/IFoodOfficialPage.jsx');
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));

  assert.match(render(page.DiagnosisBanner, { diagnosis: { verdict: 'empty_catalog', message: 'O iFood respondeu sem erro e sem itens.' } }), /realmente vazio/);
  const failure = render(page.DiagnosisBanner, { diagnosis: { verdict: 'read_error', message: 'A leitura falhou.' } });
  assert.match(failure, /Falha na leitura/); assert.match(failure, /ifo-result-bad/);
  assert.match(render(page.DiagnosisBanner, { diagnosis: { verdict: 'has_items', message: 'Itens lidos do iFood.' } }), /ifo-result-ok/);
  assert.equal(render(page.DiagnosisBanner, { diagnosis: null }), '');

  const report = render(page.DiagnosticsPanel, { report: { verdict: 'ok', message: 'Leitura correta.', steps: [
    { name: 'categories?includeItems=true', ok: true, categories: 3, items: 12 }, { name: 'categories?include_items=true (deprecated)', ok: true, categories: 3, items: 0 },
    { name: 'products', ok: false, error: 'timeout', message: 'O iFood demorou demais para responder.' }] } });
  assert.match(report, /includeItems=true/); assert.match(report, /deprecated/); assert.match(report, /timeout/); assert.match(report, /nenhum valor do cardápio/);

  const status = { configured: true, baseHost: 'merchant-api.ifood.com.br', mode: 'homologation', writesEnabled: true };
  const cards = render(page.ConnectionCards, { status, auth: { ok: true, expiresIn: 3600 }, merchants: [{ id: 'm', name: 'Loja' }], selected: { id: 'm', name: 'Loja' } });
  assert.match(cards, /Homologação \(loja de teste\)/); assert.match(cards, /bloqueadas em produção/); assert.ok(!/Desabilitadas/.test(cards));
});
