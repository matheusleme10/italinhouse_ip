// Testes (node --test) de Pausar/Reativar pela listagem: pedido sem UUID/payload, desfecho nunca "sucesso" só pelo HTTP 200,
// motivos que continuam, detalhes técnicos recolhidos, registro de evidências compartilhado. Sem rede nem navegador.
process.env.TZ = 'America/Sao_Paulo';

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import * as av from '../../src/utils/ifood-availability.js';
import { CONFIRM_HEADER } from '../../src/utils/ifood-homologation.js';
import { oplog } from '../../src/utils/ifood-oplog.js';

const MERCHANT = '6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b';
const ITEM = 'aaaaaaaa-0000-4000-8000-000000000001';
const OPTION = 'cccccccc-0000-4000-8000-000000000001';

function fakeFetch(reply) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method, headers: options.headers || {}, body: options.body });
    return { ok: reply.status < 400, status: reply.status, headers: { get: () => null }, json: async () => reply.json };
  };
  return calls;
}

const item = (extra = {}) => ({ id: ITEM, productId: 'p-1', name: 'Parmegiana de Frango', categoryName: 'Pratos', availability: 'unexplained', ...extra });
const confirmed = (extra = {}) => ({
  kind: 'item', id: ITEM, name: 'Parmegiana de Frango', action: 'reactivate', scope: 'all', scopeContexts: ['DEFAULT'], outcome: 'confirmed', ok: true, tone: 'ok',
  wrote: true, message: 'Reativado e confirmado no iFood: «Parmegiana de Frango» está disponível no canal Delivery (DEFAULT).', remaining: [],
  propagation: { confirmed: true, withinLimit: true, propagationMs: 420, limitMs: 2000, verdict: 'confirmed_within_limit' },
  before: { rootStatus: 'AVAILABLE', contexts: { DEFAULT: 'UNAVAILABLE' } }, after: { status: 'AVAILABLE', availability: 'available' },
  technical: { sent: { itemId: ITEM, statusByCatalog: [{ status: 'AVAILABLE', catalogContext: 'DEFAULT' }] }, plan: { noop: false },
    operation: { opId: 'op-123', upstreamStatus: 200, durationMs: 90 }, verification: { verdict: 'confirmed_within_limit', confirmed: true, attemptsLog: [{ attempt: 1 }] } },
  ...extra,
});

// ------------------------------------------------------------------ pedido (sem UUID nem payload)
test('o pedido leva só a intenção: ação, canal e (para adicionais) o item dono — nunca o corpo do PATCH', () => {
  assert.deepEqual(av.changeRequest({ action: 'reactivate' }), { action: 'reactivate', scope: 'all' });
  assert.deepEqual(av.changeRequest({ action: 'pause', scope: 'WHITELABEL', itemId: ITEM, catalogId: 'cat-1' }), { action: 'pause', scope: 'WHITELABEL', itemId: ITEM, catalogId: 'cat-1' });
});

test('a ação do botão acompanha a situação: disponível pausa; o resto reativa; adicional sem status não tem botão', () => {
  assert.equal(av.actionFor(item({ availability: 'available' })), 'pause');
  for (const kind of ['manual_pause', 'temporary', 'restriction', 'unexplained', 'unknown']) assert.equal(av.actionFor(item({ availability: kind })), 'reactivate', kind);
  assert.equal(av.actionFor({ available: true }), 'pause');
  assert.equal(av.actionFor({ available: false }), 'reactivate');
  assert.equal(av.canActOnOption({ available: null }), false);
  assert.equal(av.canActOnOption({ available: false }) && av.canActOnOption({ available: true }), true);
});

test('só há escolha de canal quando o catálogo tem mais de um', () => {
  assert.deepEqual(av.scopeChoices({ catalog: { context: ['DEFAULT'] } }), []);
  assert.deepEqual(av.scopeChoices({ catalog: { context: 'DEFAULT' } }), []);
  const choices = av.scopeChoices({ catalog: { context: ['default', 'WHITELABEL'] } });
  assert.deepEqual(choices.map((c) => c.id), ['all', 'DEFAULT', 'WHITELABEL']);
  assert.equal(choices[0].label, 'Todos os canais'); assert.match(choices[1].label, /Delivery/);
});

test('o alvo da linha não carrega payload e identifica item ou adicional com o item dono', () => {
  const target = av.targetFromItem(item(), { scope: 'DEFAULT' });
  assert.deepEqual([target.kind, target.id, target.action, target.scope], ['item', ITEM, 'reactivate', 'DEFAULT']);
  const option = av.targetFromOption(item(), { name: 'Adicionais' }, { id: OPTION, name: 'Bacon', available: true });
  assert.deepEqual([option.kind, option.id, option.itemId, option.action], ['option', OPTION, ITEM, 'pause']);
  assert.match(option.category, /Parmegiana de Frango › Adicionais/);
});

// ------------------------------------------------------------------ chamada HTTP
test('a escrita vai por POST com o cabeçalho de confirmação e sem montar PATCH no navegador', async () => {
  const calls = fakeFetch({ status: 200, json: confirmed() });
  const target = av.targetFromItem(item(), { scope: 'all' });
  const result = await av.changeAvailability(MERCHANT, target, 'cat-1');
  assert.equal(result.ok, true);
  const [call] = calls;
  assert.equal(call.method, 'POST');
  assert.equal(call.url, `/api/ifood/official/homologation/merchants/${MERCHANT}/availability/item/${ITEM}`);
  assert.equal(call.headers[CONFIRM_HEADER], MERCHANT);
  assert.deepEqual(JSON.parse(call.body), { action: 'reactivate', scope: 'all', catalogId: 'cat-1' });
  assert.ok(!/statusByCatalog|status"/.test(call.body));
});

test('adicional envia o item dono; item não envia itemId', async () => {
  const calls = fakeFetch({ status: 200, json: confirmed({ kind: 'option' }) });
  await av.changeAvailability(MERCHANT, av.targetFromOption(item(), { name: 'G' }, { id: OPTION, available: false }), 'cat-1');
  await av.changeAvailability(MERCHANT, av.targetFromItem(item()), 'cat-1');
  assert.equal(JSON.parse(calls[0].body).itemId, ITEM);
  assert.equal('itemId' in JSON.parse(calls[1].body), false);
  assert.match(calls[0].url, /availability\/option\//);
});

// ------------------------------------------------------------------ desfecho
test('só "confirmed" e "unchanged" são sucesso; HTTP 200 com restrição remanescente NÃO é', () => {
  const target = av.targetFromItem(item());
  assert.equal(av.interpret({ ok: true, data: confirmed() }, target).ok, true);
  assert.equal(av.interpret({ ok: true, data: confirmed() }, target).title, 'Reativado e confirmado');
  const blocked = av.interpret({ ok: true, status: 200, data: confirmed({ outcome: 'blocked', ok: false, tone: 'warn',
    remaining: [{ code: 'CATEGORY_PAUSED', label: 'Categoria pausada' }], message: '«X» continua indisponível: Categoria pausada (CATEGORY_PAUSED).' }) }, target);
  assert.equal(blocked.ok, false); assert.equal(blocked.title, 'Continua indisponível'); assert.equal(blocked.tone, 'warn');
  assert.deepEqual(blocked.remaining.map((r) => r.code), ['CATEGORY_PAUSED']);
  assert.equal(av.interpret({ ok: true, data: confirmed({ outcome: 'not_confirmed', ok: false, tone: 'bad' }) }, target).tone, 'bad');
  assert.equal(av.interpret({ ok: true, data: confirmed({ outcome: 'unverified', ok: false, tone: 'warn' }) }, target).ok, false);
  assert.equal(av.interpret({ ok: true, data: { outcome: 'resultado-novo' } }, target).ok, false);          // desfecho desconhecido nunca vira sucesso
});

test('falhas do portal e do iFood viram mensagem clara, nunca sucesso', () => {
  const target = av.targetFromItem(item());
  const blocked = av.interpret({ ok: false, status: 403, data: { detail: { code: 'not_allowed', message: 'IFOOD_WRITES_ENABLED está desligada.' } } }, target);
  assert.equal(blocked.ok, false); assert.match(blocked.message, /Operação bloqueada pelo portal/);
  const rejected = av.interpret({ ok: false, status: 502, data: { detail: { code: 'rejected', message: 'item inválido', upstreamStatus: 400, operation: { opId: 'op-9' } } } }, target);
  assert.match(rejected.message, /O iFood recusou os dados \(HTTP 400/); assert.equal(rejected.technical.operation.opId, 'op-9');
  assert.match(av.interpret({ ok: false, status: 0, data: null }, target).message, /Sem conexão/);
});

// ------------------------------------------------------------------ evidências
test('a operação entra no registro de evidências com o ID de auditoria e a conferência, e o iFood aceitar não vira "OK" se o item não ficou disponível', () => {
  const target = av.targetFromItem(item());
  const ok = av.toLogEntry(target, { ok: true, status: 200, data: confirmed() }, new Date('2026-12-03T15:00:00Z'));
  assert.equal(ok.ok, true); assert.equal(ok.opId, 'op-123'); assert.equal(ok.kind, 'confirmed');
  assert.equal(ok.verification.verdict, 'confirmed_within_limit'); assert.equal(ok.upstreamStatus, 200);
  assert.match(ok.title, /Reativar item «Parmegiana de Frango»/);
  const blocked = av.toLogEntry(target, { ok: true, status: 200, data: confirmed({ outcome: 'blocked', ok: false, message: 'continua indisponível' }) });
  assert.equal(blocked.ok, false); assert.equal(blocked.kind, 'blocked'); assert.equal(blocked.opId, 'op-123');
  const failed = av.toLogEntry(target, { ok: false, status: 403, data: { detail: { code: 'not_allowed', message: 'bloqueado' } } });
  assert.equal(failed.ok, false);
  assert.ok(!JSON.stringify([ok, blocked, failed]).match(/accessToken|clientSecret|Bearer/i));
});

test('o registro compartilhado guarda no máximo 300 operações, notifica quem assina e limpa', () => {
  oplog.clear();
  let notified = 0;
  const off = oplog.subscribe(() => { notified += 1; });
  for (let i = 0; i < 305; i += 1) oplog.add({ id: String(i) });
  assert.equal(oplog.list().length, 300); assert.equal(oplog.list()[0].id, '304');
  oplog.clear(); off(); oplog.add({ id: 'x' });
  assert.equal(notified, 306); assert.equal(oplog.list().length, 1);
  oplog.clear();
});

// ------------------------------------------------------------------ render
async function load(entry) {
  const base = resolve('node_modules/.ifood-homologation-tests');
  mkdirSync(base, { recursive: true });
  const dir = mkdtempSync(join(base, 'a-'));
  const out = join(dir, 'bundle.mjs');
  await build({ entryPoints: [resolve(entry)], bundle: true, format: 'esm', platform: 'node', outfile: out, jsx: 'automatic', logLevel: 'silent',
    loader: { '.jsx': 'jsx' }, external: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'],
    banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  return import(pathToFileURL(out).href);
}

async function renderer() {
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  return (component, props) => renderToStaticMarkup(React.createElement(component, props));
}

const stubActions = (extra = {}) => ({ pending: null, running: '', results: {}, last: null, canWrite: true, ask() {}, cancel() {}, confirm() {}, dismissLast() {}, ...extra });
const view = (extra = {}) => ({ ok: false, outcome: 'blocked', tone: 'warn', title: 'Continua indisponível', message: '«Parmegiana» continua indisponível: Categoria pausada (CATEGORY_PAUSED).',
  remaining: [{ code: 'CATEGORY_PAUSED', label: 'Categoria pausada' }], propagation: { confirmed: true, withinLimit: true, propagationMs: 380, limitMs: 2000 }, scopeContexts: ['DEFAULT'],
  before: {}, after: {}, technical: confirmed().technical, name: 'Parmegiana', ...extra });

test('tabela: cada item tem Pausar/Reativar; sem permissão de escrita os botões ficam desabilitados e explicam o porquê', async () => {
  const page = await load('src/pages/IFoodOfficialPage.jsx');
  const render = await renderer();
  const items = [item(), item({ id: 'bbbbbbbb-0000-4000-8000-000000000002', name: 'Suco', availability: 'available' })];
  const open = render(page.ItemsTable, { items, actions: stubActions(), scope: 'all' });
  assert.match(open, /<th>Ação<\/th>/); assert.equal((open.match(/>Reativar</g) || []).length, 1); assert.equal((open.match(/>Pausar</g) || []).length, 1);
  assert.ok(!/<button[^>]*disabled/.test(open));
  const locked = render(page.ItemsTable, { items, actions: stubActions({ canWrite: false }), scope: 'all' });
  assert.equal((locked.match(/<button[^>]*disabled=""[^>]*>/g) || []).length, 2); assert.match(locked, /Escritas bloqueadas neste ambiente/);
  const readOnly = render(page.ItemsTable, { items });
  assert.ok(!/<th>Ação<\/th>/.test(readOnly) && !/>Reativar</.test(readOnly));
});

test('tabela: adicional com status ganha botão; adicional sem status (não verificado) não', async () => {
  const page = await load('src/pages/IFoodOfficialPage.jsx');
  const render = await renderer();
  const groups = [{ id: 'g1', name: 'Adicionais', options: [
    { id: OPTION, name: 'Bacon', available: false, status: 'UNAVAILABLE', price: 4.5 }, { id: 'oooooooo-0000-4000-8000-000000000009', name: 'Ovo', available: null, price: 2 }] }];
  const markup = render(page.ItemsTable, { items: [item({ optionGroups: groups })], actions: stubActions(), scope: 'all' });
  const inside = markup.slice(markup.indexOf('<details'), markup.indexOf('</details>'));
  assert.equal((inside.match(/>Reativar</g) || []).length, 1); assert.match(inside, /Bacon/); assert.match(inside, /Não verificado/);
});

test('cartão de resultado: motivo que continua, conferência e detalhes técnicos recolhidos (e ocultáveis)', async () => {
  const comp = await load('src/components/ifood/AvailabilityActions.jsx');
  const render = await renderer();
  const target = av.targetFromItem(item());
  const last = { key: 'item:x', target, view: view(), at: '03/12/2026 12:00:00' };
  const markup = render(comp.ActionResultCard, { actions: stubActions({ last }) });
  assert.match(markup, /ifo-result-warn/); assert.match(markup, /Continua indisponível/); assert.match(markup, /Categoria pausada/); assert.match(markup, /CATEGORY_PAUSED/);
  assert.match(markup, /dentro do limite de 2 s/);
  assert.match(markup, /<details>\s*<summary>Detalhes técnicos \(administração\)/);
  assert.ok(!/<details[^>]*\sopen/.test(markup));                                       // recolhido por padrão
  const operator = render(comp.ActionResultCard, { actions: stubActions({ last }), showTechnical: false });
  assert.ok(!/Detalhes técnicos|statusByCatalog|op-123|aaaaaaaa-0000/.test(operator));
  const bad = render(comp.ActionResultCard, { actions: stubActions({ last: { ...last, view: view({ ok: false, tone: 'bad', title: 'Não confirmado pelo iFood', remaining: [], propagation: { confirmed: false, withinLimit: false } }) } }) });
  assert.match(bad, /ifo-result-bad/); assert.ok(!/Conferência por leitura posterior/.test(bad));
  assert.equal(render(comp.ActionResultCard, { actions: stubActions() }), '');
});

test('confirmação: pergunta em português, sem UUID, com o canal quando há mais de um', async () => {
  const comp = await load('src/components/ifood/AvailabilityActions.jsx');
  const render = await renderer();
  const target = { ...av.targetFromItem(item(), { scope: 'all' }) };
  const one = render(comp.ActionConfirm, { actions: stubActions({ pending: target }), merchantName: 'Loja Teste', snapshot: { catalog: { context: ['DEFAULT'] } }, scope: 'all', onScope() {} });
  assert.match(one, /Reativar «Parmegiana de Frango»\?/); assert.match(one, /Loja Teste/); assert.match(one, /Delivery \(DEFAULT\)/);
  assert.ok(!/<select/.test(one) && !one.includes(ITEM) && !/PATCH|statusByCatalog/.test(one));
  const many = render(comp.ActionConfirm, { actions: stubActions({ pending: target }), merchantName: 'Loja Teste', snapshot: { catalog: { context: ['DEFAULT', 'WHITELABEL'] } }, scope: 'WHITELABEL', onScope() {} });
  assert.match(many, /<select/); assert.match(many, /Cardápio digital \(WHITELABEL\)/);
  assert.equal(render(comp.ActionConfirm, { actions: stubActions(), snapshot: null, scope: 'all', onScope() {} }), '');
});
