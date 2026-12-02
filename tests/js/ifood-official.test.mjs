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
  assert.deepEqual(util.countByAvailability(items), { available: 1, manual_pause: 1, temporary: 1, restriction: 1 });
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

test('origem dos motivos: oficial x deduzida', () => {
  assert.match(util.reasonsSourceLabel(snapshot), /lista oficial/);
  const derived = { items: items.map((i) => ({ ...i, reasonsSource: 'derived' })) };
  assert.match(util.reasonsSourceLabel(derived), /deduzidos/);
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
