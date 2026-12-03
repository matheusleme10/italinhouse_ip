// Testes (node --test) da tela administrativa da API oficial do iFood: utilitários puros + render no servidor
// dos componentes com dados fictícios (sem rede, sem navegador). Rode: npm run test:js
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import * as util from '../../src/utils/ifood-official.js';

const reason = (code, kind, scope, label, known = true) => ({ code, kind, scope, label, known });
const items = [
  { id: 'i1', productId: 'p1', name: 'Risoto', categoryName: 'Pratos', price: 30, availability: 'available', reasons: [], reasonsSource: 'ifood', optionGroups: [] },
  { id: 'i2', productId: 'p2', name: 'Lasanha', categoryName: 'Pratos', price: 25.5, availability: 'manual_pause', reasonsSource: 'ifood',
    reasons: [reason('ITEM_PAUSED', 'manual_pause', 'item', 'Item pausado')], optionGroups: [{ id: 'g1', name: 'Molhos', status: 'AVAILABLE', pausedOptions: 1,
      options: [{ id: 'o1', name: 'Pesto', price: 2, status: 'UNAVAILABLE', available: false }] }] },
  { id: 'i3', productId: 'p3', name: 'Pizza', categoryName: 'Pratos', price: 10, availability: 'temporary', reasonsSource: 'ifood',
    reasons: [reason('ITEM_OUT_OF_STOCK', 'temporary', 'item', 'Item sem estoque')], optionGroups: [] },
  { id: 'i4', productId: 'p4', name: 'Café', categoryName: 'Bebidas', price: null, availability: 'restriction', reasonsSource: 'ifood', partialContexts: true,
    reasons: [reason('ITEM_PRICE_MISSING', 'restriction', 'item', 'Item sem preço'), reason('CODIGO_NOVO', 'restriction', 'item', 'Restrição não catalogada', false)], optionGroups: [] },
];
const snapshot = { merchantId: 'm', catalog: { catalogId: 'cat-1' }, warnings: [], cached: false, items,
  summary: { categories: 2, items: 4, unavailableItems: 3, pausedOptions: 1, itemsWithChannelDivergence: 1 } };

test('contagem, filtros e busca (sem acento, por motivo)', () => {
  assert.deepEqual(util.countByAvailability(items), { available: 1, manual_pause: 1, temporary: 1, restriction: 1, unexplained: 0, unknown: 0 });
  assert.equal(util.filterItems(items).length, 3);                                           // padrão: só indisponíveis
  assert.deepEqual(util.filterItems(items, { kind: 'manual_pause' }).map((i) => i.id), ['i2']);
  assert.equal(util.filterItems(items, { kind: 'all' }).length, 4);
  assert.deepEqual(util.filterItems(items, { kind: 'all', query: 'cafe' }).map((i) => i.id), ['i4']);
  assert.deepEqual(util.filterItems(items, { kind: 'all', query: 'out_of_stock' }).map((i) => i.id), ['i3']);
});

test('motivos agregados preservam o código original e marcam os não catalogados', () => {
  const r = util.summarizeReasons(items);
  assert.equal(r.length, 4);
  assert.equal(r.find((x) => x.code === 'CODIGO_NOVO').known, false);
  assert.ok(r.every((x) => x.count === 1));
});

test('origem dos motivos: oficial x estado (status) sem código de motivo', () => {
  assert.match(util.reasonsSourceLabel(snapshot), /lista oficial/);
  const statusOnly = { items: items.map((i) => ({ ...i, reasonsSource: 'status' })) };
  assert.match(util.reasonsSourceLabel(statusOnly), /status UNAVAILABLE/);
  assert.match(util.reasonsSourceLabel(statusOnly), /não é presumida pausa manual/);
  assert.ok(!/lista oficial/.test(util.reasonsSourceLabel(statusOnly)));
});

// ---- Regressão: itens como o servidor os devolve para o caso reportado (UNAVAILABLE na raiz/DEFAULT, ausentes de unsellableItems)
const status = (code) => ({ code, kind: 'unexplained', scope: 'item', label: 'Item com status UNAVAILABLE no canal; o iFood não informou o motivo', known: true, source: 'status' });
const real = (id, name, availability, extra = {}) => ({ id, productId: `p-${id}`, name, categoryName: 'Pratos', price: 30, optionGroups: [], reasons: [], reasonsSource: 'none',
  status: 'AVAILABLE', rootStatus: 'AVAILABLE', statusContext: 'DEFAULT', statusSource: 'modifier', availability, available: availability === 'available', ...extra });
const unexplained = { availability: 'unexplained', status: 'UNAVAILABLE', rootStatus: 'UNAVAILABLE', reasons: [status('ITEM_STATUS_UNAVAILABLE')], reasonsSource: 'status' };
const reported = [
  real('parmegiana', 'Parmegiana de Frango', 'unexplained', unexplained),
  real('espaguete', 'Espaguete à Bolonhesa', 'unexplained', unexplained),
  real('hamburguer', 'Hambúrguer Clássico', 'unexplained', unexplained),
  real('sanduiche', 'Sanduíche', 'available'),
  real('reativada-so-na-raiz', 'Raiz reativada', 'unexplained', { ...unexplained, rootStatus: 'AVAILABLE', rootDiffersFromContext: true }),
  real('sem-status', 'Sem status', 'unknown', { status: null, rootStatus: null }),
];

test('contagens, filtros e listagem usam a mesma regra (nenhum item indisponível aparece como disponível)', () => {
  const counts = util.countByAvailability(reported);
  assert.deepEqual(counts, { available: 1, manual_pause: 0, temporary: 0, restriction: 0, unexplained: 4, unknown: 1 });
  assert.equal(Object.values(counts).reduce((a, b) => a + b, 0), reported.length);
  const bad = util.filterItems(reported, { kind: 'unavailable' });
  const good = util.filterItems(reported, { kind: 'available' });
  assert.equal(bad.length + good.length, reported.length);                                    // um é o complemento exato do outro
  assert.deepEqual(good.map((i) => i.id), ['sanduiche']);
  assert.ok(good.every(util.isAvailable) && bad.every((i) => !util.isAvailable(i)));
  assert.equal(bad.length, counts.unexplained + counts.unknown + counts.manual_pause + counts.temporary + counts.restriction);
  assert.deepEqual(util.filterItems(reported, { kind: 'unexplained' }).map((i) => i.id).sort(), ['espaguete', 'hamburguer', 'parmegiana', 'reativada-so-na-raiz']);
  assert.deepEqual(util.filterItems(reported, { kind: 'unknown' }).map((i) => i.id), ['sem-status']);
  assert.deepEqual(util.filterItems(reported, { kind: 'manual_pause' }), []);                 // não se presume pausa manual
});

test('indisponibilidade sem motivo não é rotulada como pausa manual; sem status é "não verificado"', () => {
  assert.equal(util.AVAILABILITY.unexplained.label, 'Indisponível (motivo não informado)');
  assert.notEqual(util.AVAILABILITY.unexplained.label, util.AVAILABILITY.manual_pause.label);
  assert.equal(util.AVAILABILITY.unknown.label, 'Não verificado');
  assert.deepEqual(util.AVAILABILITY_ORDER.slice().sort(), Object.keys(util.AVAILABILITY).sort());
  const reasons = util.summarizeReasons(reported);
  assert.equal(reasons.length, 1);
  assert.deepEqual([reasons[0].code, reasons[0].source, reasons[0].count], ['ITEM_STATUS_UNAVAILABLE', 'status', 4]);
});

test('status geral x status do canal, com a origem do valor', () => {
  assert.equal(util.statusLine(reported[4]), 'Status geral AVAILABLE · DEFAULT UNAVAILABLE (modificador do canal)');
  assert.equal(util.statusLine({ rootStatus: 'UNAVAILABLE', status: 'UNAVAILABLE', statusContext: 'DEFAULT', statusSource: 'inherited' }), 'Status geral UNAVAILABLE · DEFAULT UNAVAILABLE (herdado da raiz)');
  assert.equal(util.statusLine(reported[5]), 'Status geral — · DEFAULT — (modificador do canal)');
});

test('adicionais seguem a mesma regra: indisponível, bloqueado pelo grupo ou não verificado (nunca "disponível" por omissão)', () => {
  assert.deepEqual(util.optionState({ available: true }), { label: 'Disponível', tone: 'ok' });
  assert.deepEqual(util.optionState({ available: false, blockedBy: 'option' }), { label: 'Indisponível', tone: 'unexplained' });
  assert.deepEqual(util.optionState({ available: false, blockedBy: 'group' }), { label: 'Indisponível (grupo)', tone: 'unexplained' });
  assert.deepEqual(util.optionState({ available: null }), { label: 'Não verificado', tone: 'unknown' });
  assert.deepEqual(util.optionState({}), { label: 'Não verificado', tone: 'unknown' });
});

test('formatação de preço e duração', () => {
  assert.match(util.formatPrice(25.5), /25,50/);
  assert.equal(util.formatPrice(null), '—');
  assert.equal(util.formatDuration(21600), '6 h 00 min');
  assert.equal(util.formatDuration(1800), '30 min');
  assert.equal(util.formatDuration(NaN), '—');
});

test('mensagens de erro em português, sem vazar o corpo bruto', () => {
  assert.match(util.describeError({ status: 401 }), /sessão expirou/);
  assert.match(util.describeError({ status: 403, data: { detail: 'x' } }), /administradores/);
  assert.match(util.describeError({ status: 503, data: { detail: { code: 'config', message: 'IFOOD_CLIENT_SECRET faltando' } } }), /não estão configuradas/);
  const rl = util.describeError({ status: 429, data: { detail: { code: 'rate_limited', message: 'm', retryAfter: 42 } } });
  assert.match(rl, /limitou/); assert.match(rl, /42s/);
  assert.match(util.describeError({ status: 502, data: { detail: { code: 'auth', upstreamStatus: 401, message: 'Credenciais recusadas' } } }), /HTTP 401 do iFood/);
  assert.match(util.describeError({ status: 0 }), /Sem conexão/);
});

test('cliente só usa GET e rotas de leitura', async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push([url, options]); return { ok: true, status: 200, headers: { get: () => null }, json: async () => ({}) }; };
  await util.ifoodApi.status(); await util.ifoodApi.authCheck(true); await util.ifoodApi.merchants();
  await util.ifoodApi.merchant('a/b'); await util.ifoodApi.catalogs('x'); await util.ifoodApi.catalog('x', { catalogId: 'c', refresh: true });
  assert.ok(calls.every(([url, options]) => url.startsWith('/api/ifood/official/') && !options.method && options.credentials === 'same-origin'));
  assert.equal(calls[3][0], '/api/ifood/official/merchants/a%2Fb');
  assert.equal(calls[5][0], '/api/ifood/official/merchants/x/catalog?catalogId=c&refresh=true');
});

test('componentes renderizam com dados reais simulados, sem botões de escrita nem segredos', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'ifo-'));
  const out = join(dir, 'page.mjs');
  await build({ entryPoints: [resolve('src/pages/IFoodOfficialPage.jsx')], bundle: true, format: 'esm', platform: 'node', outfile: out,
    jsx: 'automatic', logLevel: 'silent', loader: { '.jsx': 'jsx' }, banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  const page = await import(pathToFileURL(out).href);
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const h = (c, p) => renderToStaticMarkup(React.createElement(c, p));

  const cards = h(page.ConnectionCards, { status: { configured: true, baseHost: 'merchant-api.ifood.com.br', mode: 'read_only', restrictedToAllowlist: true, allowedMerchants: 1 },
    auth: { ok: true, expiresIn: 21600 }, merchants: [{ id: 'm', name: 'Loja Teste' }], selected: { id: 'm', name: 'Loja Teste' } });
  assert.match(cards, /Credenciais configuradas/); assert.match(cards, /Autenticado/); assert.match(cards, /Loja Teste/);
  assert.match(cards, /Desabilitadas/); assert.match(cards, /6 h 00 min/);

  const failed = h(page.ConnectionCards, { status: { configured: true, mode: 'read_only' }, auth: { ok: false, message: 'O iFood recusou a autenticação' }, merchants: null, selected: null });
  assert.match(failed, /Falhou/); assert.match(failed, /recusou/);
  assert.match(h(page.ConnectionCards, { status: { configured: false, mode: 'read_only' }, auth: null, merchants: null, selected: null }), /Credenciais ausentes/);

  const summary = h(page.ReasonsSummary, { snapshot });
  for (const code of ['ITEM_PAUSED', 'ITEM_OUT_OF_STOCK', 'ITEM_PRICE_MISSING', 'CODIGO_NOVO']) assert.ok(summary.includes(code), code);
  assert.match(summary, /não catalogado/); assert.match(summary, /Pausa manual/); assert.match(summary, /Indisponibilidade temporária/);
  assert.match(summary, /lista oficial/); assert.match(summary, /status diferente entre canais/);

  const table = h(page.ItemsTable, { items: util.filterItems(items) });
  assert.match(table, /Lasanha/); assert.match(table, /Pesto/); assert.match(table, /ifo-opt-paused/); assert.match(table, /R\$\s?25,50/);
  assert.ok(!table.includes('Risoto'));                                                      // disponível fora do filtro padrão
  assert.match(h(page.ItemsTable, { items: [] }), /Nenhum item/);

  const catalogs = h(page.CatalogsPanel, { catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT'], status: 'AVAILABLE' }], selectedId: 'cat-1', onSelect() {} });
  assert.match(catalogs, /cat-1/); assert.match(catalogs, /DEFAULT/);
  const merchant = h(page.MerchantPanel, { overview: { merchantId: 'm', details: { name: 'Loja Teste' }, status: [{ operation: 'DELIVERY', state: { state: 'OK' } }], warnings: [],
    storeReasons: [{ code: 'STORE_INTERRUPTION', kind: 'temporary', scope: 'store', label: 'Loja com interrupção programada/ativa', start: 'a', end: 'b' }] } });
  assert.match(merchant, /interrupção/); assert.match(merchant, /DELIVERY OK/);

  const all = cards + summary + table + catalogs + merchant;
  assert.ok(!/pausar|reativar/i.test(table) || /Pausa manual/.test(table));                 // nenhuma ação de escrita nas tabelas
  assert.ok(!/<button[^>]*>\s*(Pausar|Reativar)/i.test(all));
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(all));
});

test('painel renderiza o caso reportado: indisponíveis visíveis, status geral x canal, adicionais e leitura recente', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'ifo-av-'));
  const out = join(dir, 'page.mjs');
  await build({ entryPoints: [resolve('src/pages/IFoodOfficialPage.jsx')], bundle: true, format: 'esm', platform: 'node', outfile: out,
    jsx: 'automatic', logLevel: 'silent', loader: { '.jsx': 'jsx' }, banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  const page = await import(pathToFileURL(out).href);
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const h = (c, p) => renderToStaticMarkup(React.createElement(c, p));

  const withAddons = reported.map((i) => (i.id === 'sanduiche' ? { ...i, optionGroups: [{ id: 'g1', name: 'Molhos', status: 'AVAILABLE', unavailableOptions: 1, unknownOptions: 1, options: [
    { id: 'o1', name: 'Pesto', price: 2, status: 'UNAVAILABLE', available: false, blockedBy: 'option' },
    { id: 'o2', name: 'Barbecue', price: 2, status: null, available: null }] }] } : i));
  const snap = { merchantId: 'm', catalog: { catalogId: 'cat-1', statusContext: 'DEFAULT' }, warnings: [], cached: false, fetchedAt: '2026-12-03T15:00:00+00:00', items: withAddons,
    summary: { categories: 4, items: 6, unavailableItems: 5, unknownItems: 1, unavailableOptions: 1, unknownOptions: 1, itemsWithRootContextDivergence: 1, itemsWithChannelDivergence: 0 } };

  const summary = h(page.ReasonsSummary, { snapshot: snap });
  assert.match(summary, /Indisponível \(motivo não informado\)/); assert.match(summary, /Não verificado/);
  assert.match(summary, /Status avaliado no canal DEFAULT/); assert.match(summary, /Leitura do iFood em/);
  assert.match(summary, /status geral diferente do status do canal/); assert.match(summary, /ITEM_STATUS_UNAVAILABLE/);
  assert.match(summary, /sem código de motivo/); assert.match(summary, /1 complemento\(s\) indisponível/); assert.match(summary, /1 complemento\(s\) sem status/);
  assert.ok(!/<strong>[1-9]\d*<\/strong><span>Pausa manual/.test(summary));                      // nenhuma "pausa manual" presumida

  const table = h(page.ItemsTable, { items: util.filterItems(withAddons, { kind: 'all' }) });
  assert.match(table, /Parmegiana de Frango/); assert.match(table, /Status geral AVAILABLE · DEFAULT UNAVAILABLE \(modificador do canal\)/);
  assert.match(table, /Status geral difere do status do canal/); assert.match(table, /sem status nem restrição na leitura/);
  assert.match(table, /Indisponível<\/span>/); assert.match(table, /Não verificado<\/span>/); assert.match(table, /há indisponíveis/); assert.match(table, /há não verificados/);
  const visible = h(page.ItemsTable, { items: util.filterItems(withAddons) });                    // filtro padrão: tudo que não está disponível
  assert.ok(!visible.includes('Sanduíche') && visible.includes('Parmegiana de Frango') && visible.includes('Sem status'));
});
