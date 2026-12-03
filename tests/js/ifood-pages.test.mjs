// Testes (node --test) da separação da API iFood em páginas: visões (contagens = linhas), listagem operacional sem UUID/payload,
// cardápio por categoria, detalhes técnicos recolhidos e a homologação exclusiva da administração. Sem rede nem navegador.
process.env.TZ = 'America/Sao_Paulo';

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import * as views from '../../src/utils/ifood-views.js';
import * as nav from '../../src/utils/ifood-nav.js';
import { ADMIN_TABS } from '../../src/constants.js';

const ITEM = 'aaaaaaaa-0000-4000-8000-000000000001';
const MERCHANT = '6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b';
const mk = (id, name, category, availability, extra = {}) => ({ id: `${id}-0000-4000-8000-000000000000`, productId: `p-${id}`, name, categoryId: `cat-${category}`, categoryName: category,
  price: 25.5, availability, reasons: [], ...extra });

const ITEMS = [
  mk('a1', 'Parmegiana', 'Pratos', 'manual_pause', { reasons: [{ code: 'ITEM_PAUSED', label: 'Item pausado', kind: 'manual_pause', scope: 'item' }], status: 'UNAVAILABLE', rootStatus: 'AVAILABLE', statusContext: 'DEFAULT', statusSource: 'modifier' }),
  mk('a2', 'Lasanha', 'Pratos', 'available'),
  mk('a3', 'Suco', 'Bebidas', 'unexplained'),
  mk('a4', 'Refrigerante', 'Bebidas', 'unknown'),
  mk('a5', 'Pudim', 'Sobremesas', 'temporary', { reasons: [{ code: 'ITEM_OUT_OF_STOCK', label: 'Sem estoque', kind: 'temporary', scope: 'item' }] }),
  mk('a6', 'Torta', 'Sobremesas', 'available', { categoryStatus: 'AVAILABLE' }),
];
const SNAPSHOT = {
  merchantId: MERCHANT, catalog: { catalogId: 'cat-1', statusContext: 'DEFAULT', context: ['DEFAULT'] }, warnings: [], cached: false, fetchedAt: '2026-12-03T15:00:00+00:00',
  categories: [{ id: 'cat-Sobremesas', name: 'Sobremesas', status: 'AVAILABLE', index: 2 }, { id: 'cat-Pratos', name: 'Pratos', status: 'UNAVAILABLE', index: 0 },
    { id: 'cat-Bebidas', name: 'Bebidas', status: 'AVAILABLE', index: 1 }, { id: 'cat-Vazia', name: 'Categoria vazia', status: 'AVAILABLE', index: 3 }],
  items: ITEMS, summary: { categories: 4, items: 6 },
};

// ------------------------------------------------------------------ visões: contagem = linhas
test('contagens das abas são exatamente as linhas listadas (mesma regra para indicadores, filtros e lista)', () => {
  const counts = views.viewCounts(ITEMS);
  assert.deepEqual([counts.all, counts.available, counts.unavailable], [6, 2, 4]);
  for (const view of ['unavailable', 'available', 'all']) assert.equal(views.listItems(ITEMS, { view }).length, counts[view], view);
  assert.equal(counts.byKind.unknown, 1);                                                    // não verificado conta como indisponível, nunca como disponível
  const byKindTotal = views.KIND_CHOICES.reduce((sum, kind) => sum + counts.byKind[kind], 0);
  assert.equal(byKindTotal, counts.unavailable);
  for (const kind of views.KIND_CHOICES) assert.equal(views.listItems(ITEMS, { view: 'unavailable', kind }).length, counts.byKind[kind], kind);
});

test('categoria e pesquisa recortam contagens e lista juntas; motivo refina só os indisponíveis', () => {
  const scope = { category: 'cat-Bebidas' };
  const counts = views.viewCounts(ITEMS, scope);
  assert.deepEqual([counts.all, counts.available, counts.unavailable], [2, 0, 2]);
  assert.equal(views.listItems(ITEMS, { view: 'unavailable', ...scope }).length, 2);
  assert.equal(views.listItems(ITEMS, { view: 'all', query: 'pudim' }).length, 1);
  assert.equal(views.viewCounts(ITEMS, { query: 'pudim' }).all, 1);
  assert.deepEqual(views.reasonChoices(ITEMS).map((r) => r.code).sort(), ['ITEM_OUT_OF_STOCK', 'ITEM_PAUSED']);
  assert.equal(views.listItems(ITEMS, { view: 'unavailable', reason: 'ITEM_PAUSED' }).map((i) => i.name).join(), 'Parmegiana');
  assert.deepEqual(views.reasonChoices(ITEMS, { category: 'cat-Bebidas' }), []);              // sem motivos informados nesta categoria
});

test('categorias seguem a ordem do iFood, mostram as vazias e o agrupamento só esconde vazias quando há filtro', () => {
  const choices = views.categoryChoices(SNAPSHOT);
  assert.deepEqual(choices.map((c) => [c.name, c.count]), [['Pratos', 2], ['Bebidas', 2], ['Sobremesas', 2], ['Categoria vazia', 0]]);
  const all = views.groupByCategory(ITEMS, SNAPSHOT);
  assert.equal(all.length, 4); assert.equal(all[3].items.length, 0);
  assert.equal(all.reduce((sum, g) => sum + g.items.length, 0), ITEMS.length);
  const filtered = views.groupByCategory(ITEMS, SNAPSHOT, { view: 'unavailable' });
  assert.deepEqual(filtered.map((g) => g.name), ['Pratos', 'Bebidas', 'Sobremesas']);
  assert.equal(views.groupByCategory(ITEMS, SNAPSHOT, { category: 'cat-Bebidas' }).length, 1);
});

test('unidade e catálogo aparecem com nomes legíveis (o ID só desambigua nomes repetidos)', () => {
  assert.deepEqual(views.merchantOptions([{ id: 'aaaa1111', name: 'Loja Centro' }, { id: 'bbbb2222', name: 'Loja Sul' }]).map((o) => o.label), ['Loja Centro', 'Loja Sul']);
  assert.deepEqual(views.merchantOptions([{ id: 'aaaa1111', name: 'Loja' }, { id: 'bbbb2222', name: 'Loja' }]).map((o) => o.label), ['Loja (…1111)', 'Loja (…2222)']);
  assert.equal(views.catalogLabel({ catalogId: 'x', context: ['DEFAULT', 'WHITELABEL'] }), 'Delivery (DEFAULT) + Cardápio digital (WHITELABEL)');
  assert.equal(views.catalogLabel({ catalogId: 'x' }), 'Catálogo');
  assert.equal(views.unavailableOptionCount({ optionGroups: [{ options: [{ available: false }, { available: true }, { available: null }] }] }), 1);
});

test('navegação: as cinco páginas existem no menu e a aba antiga única "API iFood" saiu', () => {
  assert.deepEqual(nav.IFOOD_TAB_IDS, ['ifood-menu', 'ifood-avail', 'ifood-store', 'ifood-integ', 'ifood-homolog']);
  assert.equal(new Set(nav.IFOOD_TAB_IDS).size, 5);
  for (const id of nav.IFOOD_TAB_IDS) assert.ok(ADMIN_TABS.some((tab) => tab.id === id), id);
  assert.ok(!ADMIN_TABS.some((tab) => tab.id === 'ifood'));
  assert.ok(nav.isIfoodTab('ifood-avail') && !nav.isIfoodTab('cats') && !nav.isIfoodTab('ifood'));
  assert.equal(nav.ifoodPage('desconhecida').id, 'ifood-menu');
  // as abas existentes de monitoramento continuam no menu
  for (const id of ['network', 'franch', 'items', 'cats', 'rank', 'forneria', 'revenue', 'alerts', 'access', 'notify', 'update']) assert.ok(ADMIN_TABS.some((tab) => tab.id === id), id);
});

// ------------------------------------------------------------------ render
async function load(contents) {
  const base = resolve('node_modules/.ifood-homologation-tests');
  mkdirSync(base, { recursive: true });
  const dir = mkdtempSync(join(base, 'p-'));
  const out = join(dir, 'bundle.mjs');
  await build({ stdin: { contents, resolveDir: resolve('.'), loader: 'jsx' }, bundle: true, format: 'esm', platform: 'node', outfile: out, jsx: 'automatic', logLevel: 'silent',
    loader: { '.jsx': 'jsx' }, external: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'],
    banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  return import(pathToFileURL(out).href);
}

async function env() {
  const mod = await load(`
    export { IFoodContext } from './src/pages/ifood/IFoodContext.js';
    export { IFoodAvailabilityPage } from './src/pages/ifood/IFoodAvailabilityPage.jsx';
    export { IFoodMenuPage } from './src/pages/ifood/IFoodMenuPage.jsx';
    export { IFoodStorePage } from './src/pages/ifood/IFoodStorePage.jsx';
    export { IFoodIntegrationsPage } from './src/pages/ifood/IFoodIntegrationsPage.jsx';
    export { IFoodHomologationPage } from './src/pages/ifood/IFoodHomologationPage.jsx';
    export { AvailabilityTable } from './src/components/ifood/AvailabilityTable.jsx';
    export { MenuByCategory } from './src/components/ifood/MenuByCategory.jsx';
    export { ActionResultCard } from './src/components/ifood/AvailabilityActions.jsx';
  `);
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));
  const stubActions = (extra = {}) => ({ pending: null, running: '', results: {}, last: null, canWrite: true, ask() {}, cancel() {}, confirm() {}, dismissLast() {}, ...extra });
  const wsBase = {
    status: { configured: true, writesEnabled: true, mode: 'homologation' }, auth: { ok: true, expiresIn: 3600 }, merchants: [{ id: MERCHANT, name: 'Loja Teste' }], merchantId: MERCHANT,
    selected: { id: MERCHANT, name: 'Loja Teste' }, overview: { merchantId: MERCHANT, details: { name: 'Loja Teste' }, status: [], warnings: [], storeReasons: [] },
    catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT'], status: 'AVAILABLE' }], catalogId: 'cat-1', snapshot: SNAPSHOT, errors: {}, busy: {}, report: null,
    guard: { canWrite: true, blockers: [], stage: 'preview', writesEnabled: true, testMerchantConfigured: true, testMerchantId: MERCHANT, merchantIsTest: true, auditStorage: true },
    guardError: '', loadGuard() {}, scope: 'all', setScope() {}, actions: stubActions(), connect() {}, loadCatalog() {}, ensureCatalog() {}, diagnose() {}, setMerchantId() {},
    canSeeTechnical: true, go() {},
  };
  const page = (name, extra = {}) => render(({ children }) => React.createElement(mod.IFoodContext.Provider, { value: { ...wsBase, ...extra } }, children), { children: React.createElement(mod[name]) });
  return { mod, render, page, React, stubActions };
}

const outsideDetails = (markup) => markup.replace(/<details[\s\S]*?<\/details>/g, '');

test('listagem operacional: produto, categoria, unidade, preço, situação e botões; UUID e códigos só nos detalhes técnicos recolhidos', async () => {
  const { mod, render, stubActions } = await env();
  const table = render(mod.AvailabilityTable, { items: ITEMS.slice(0, 3), actions: stubActions(), scope: 'all', unitName: 'Loja Teste', showTechnical: true });
  for (const head of ['Produto', 'Categoria', 'Unidade', 'Preço', 'Situação', 'Ação']) assert.match(table, new RegExp(`<th>${head}</th>`), head);
  assert.match(table, /Parmegiana/); assert.match(table, /Loja Teste/); assert.match(table, /R\$\s?25,50/); assert.match(table, /Pausa manual/); assert.match(table, /Item pausado/);
  assert.equal((table.match(/>Reativar</g) || []).length, 2); assert.equal((table.match(/>Pausar</g) || []).length, 1);
  assert.match(table, /<details class="ifo-tech">\s*<summary>Detalhes técnicos<\/summary>/); assert.ok(!/<details class="ifo-tech" open/.test(table));
  const visible = outsideDetails(table);
  assert.ok(!visible.includes(ITEM) && !/-0000-4000-8000/.test(visible), 'UUID fora dos detalhes técnicos');
  assert.ok(!/ITEM_PAUSED|statusByCatalog|PATCH|HTTP/.test(visible), 'código/payload fora dos detalhes técnicos');
  assert.ok(table.includes('ITEM_PAUSED'));                                                    // o código continua disponível, recolhido, para a administração
  const operator = render(mod.AvailabilityTable, { items: ITEMS.slice(0, 3), actions: stubActions(), scope: 'all', unitName: 'Loja Teste', showTechnical: false });
  assert.ok(!/Detalhes técnicos|ITEM_PAUSED|-0000-4000-8000/.test(operator));
  assert.match(render(mod.AvailabilityTable, { items: [] }), /Nenhum produto/);
  assert.match(render(mod.AvailabilityTable, { items: [ITEMS[2]] }), /não informou o motivo/);
  assert.match(render(mod.AvailabilityTable, { items: [ITEMS[3]] }), /Sem status na leitura/);
  assert.match(render(mod.AvailabilityTable, { items: [{ ...ITEMS[0], categoryStatus: 'UNAVAILABLE' }] }), /categoria pausada/);
});

test('página Disponibilidade: abas com contagem, filtros (categoria, tipo, motivo), unidade e nenhuma informação técnica à vista', async () => {
  const { page } = await env();
  const markup = page('IFoodAvailabilityPage');
  assert.match(markup, /Indisponíveis \(4\)/); assert.match(markup, /Disponíveis \(2\)/); assert.match(markup, /Todos \(6\)/);
  assert.match(markup, /aria-label="Categoria"/); assert.match(markup, /aria-label="Tipo de indisponibilidade"/); assert.match(markup, /aria-label="Motivo"/);
  assert.match(markup, /Pratos \(2\)/); assert.match(markup, /Sem estoque \(1\)/); assert.match(markup, /Pausa manual \(1\)/); assert.match(markup, /Não verificado \(1\)/);
  assert.match(markup, /4 produto\(s\) na lista/);                                             // lista = contagem da aba padrão
  assert.match(markup, /Parmegiana/); assert.ok(!markup.includes('Lasanha'));                  // disponível fora da aba padrão
  assert.match(markup, /Loja Teste/);
  const visibleText = outsideDetails(markup).replace(/<[^>]+>/g, ' ');                       // só o texto que o operador lê (valores internos de <option> não contam)
  assert.ok(!/-0000-4000-8000|ITEM_PAUSED|ITEM_OUT_OF_STOCK|statusByCatalog|PATCH|HTTP \d/.test(visibleText));
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(markup));
});

test('página Disponibilidade: sem escrita liberada explica o bloqueio; sem leitura mostra o estado, sem unidade pede a seleção', async () => {
  const { page } = await env();
  const locked = page('IFoodAvailabilityPage', { guard: { canWrite: false, blockers: ['IFOOD_WRITES_ENABLED está desligada neste ambiente.'] } });
  assert.match(locked, /Pausar e reativar estão bloqueados/); assert.match(locked, /IFOOD_WRITES_ENABLED/);
  assert.match(page('IFoodAvailabilityPage', { snapshot: null, busy: { catalog: true } }), /Consultando o iFood/);
  // O detalhe do erro está no aviso vermelho do topo (IFoodWorkspace); a página só diz o estado e oferece "Tentar novamente" (sem repetir).
  const failed = page('IFoodAvailabilityPage', { snapshot: null, errors: { catalog: 'Falha de rede ao falar com o iFood.' } });
  assert.match(failed, /Não foi possível ler o catálogo desta unidade/); assert.match(failed, /Tentar novamente/); assert.ok(!/Falha de rede/.test(failed), 'mensagem repetida');
  assert.match(page('IFoodAvailabilityPage', { merchantId: '' }), /Selecione uma unidade/);
  const connecting = page('IFoodAvailabilityPage', { merchantId: '', loadingUnits: true });                    // ainda conectando: não pede para "selecionar"
  assert.match(connecting, /Conectando ao iFood/); assert.ok(!/Selecione uma unidade/.test(connecting));
});

// ------------------------------------------------------------------ adicionais e rótulos (revisão final)
const WITH_OPTIONS = [
  mk('b1', 'Filé com Fritas', 'Pratos', 'available', { optionGroups: [{ id: 'g1', name: 'Adicionais', status: 'AVAILABLE', options: [
    { id: 'o1', name: 'Bacon extra', price: 4.5, available: false, availability: 'unexplained' }, { id: 'o2', name: 'Queijo extra', price: 3, available: true, availability: 'available' }] }] }),
  mk('b2', 'Sanduíche', 'Lanches', 'available', { optionGroups: [{ id: 'g2', name: 'Molhos', status: 'AVAILABLE', options: [{ id: 'o3', name: 'Barbecue', price: 2, available: true, availability: 'available' }] }] }),
  mk('b3', 'Hambúrguer', 'Lanches', 'manual_pause', { reasons: [{ code: 'ITEM_PAUSED', label: 'Item pausado', kind: 'manual_pause', scope: 'item' }],
    optionGroups: [{ id: 'g3', name: 'Extras', status: 'AVAILABLE', options: [{ id: 'o4', name: 'Cheddar', price: 3, available: false, availability: 'unexplained' }] }] }),
  mk('b4', 'Suco', 'Bebidas', 'available'),
];

test('adicionais: filtro "só com adicional indisponível" vale em qualquer situação do produto e a contagem bate com a lista', () => {
  const counts = views.viewCounts(WITH_OPTIONS);
  assert.equal(counts.optionsDown, 2);
  const shown = views.listItems(WITH_OPTIONS, { view: 'all', options: 'unavailable' });
  assert.deepEqual(shown.map((i) => i.name), ['Filé com Fritas', 'Hambúrguer']);                    // produto disponível COM adicional pausado aparece
  assert.equal(shown.length, counts.optionsDown);
  assert.deepEqual(views.listItems(WITH_OPTIONS, { view: 'available', options: 'unavailable' }).map((i) => i.name), ['Filé com Fritas']);
  assert.equal(views.listItems(WITH_OPTIONS, { view: 'all', options: '' }).length, 4);              // sem o filtro nada muda
  assert.equal(views.viewCounts(WITH_OPTIONS, { category: 'cat-Lanches' }).optionsDown, 1);          // o recorte de categoria vale também aqui
  assert.equal(views.hasOptionDown(WITH_OPTIONS[3]), false);
});

test('motivo sintetizado pelo status vira frase curta e não repete a situação; códigos do iFood continuam com o rótulo original', () => {
  const synthesized = mk('c1', 'Espaguete', 'Pratos', 'unexplained', { reasons: [{ code: 'ITEM_STATUS_UNAVAILABLE', label: 'Item com status UNAVAILABLE no canal; o iFood não informou o motivo', kind: 'unexplained', scope: 'item', source: 'status' }] });
  const coded = mk('c2', 'Hambúrguer', 'Lanches', 'manual_pause', { reasons: [{ code: 'ITEM_PAUSED', label: 'Item pausado', kind: 'manual_pause', scope: 'item', source: 'ifood' }] });
  assert.deepEqual(views.uniqueReasonLabels(synthesized), []);                                      // a lista não repete "motivo não informado"
  assert.deepEqual(views.uniqueReasonLabels(coded), ['Item pausado']);
  const choices = views.reasonChoices([synthesized, coded]);
  assert.equal(choices.find((c) => c.code === 'ITEM_STATUS_UNAVAILABLE').label, views.NO_REASON_LABEL);
  assert.equal(views.NO_REASON_LABEL, 'Motivo não informado pelo iFood');
  assert.equal(choices.find((c) => c.code === 'ITEM_PAUSED').label, 'Item pausado');
});

test('tabela de disponibilidade: rótulos para o celular, aviso de adicional indisponível e grupos abertos só quando o filtro de adicionais está ativo', async () => {
  const { mod, render, stubActions } = await env();
  const closed = render(mod.AvailabilityTable, { items: WITH_OPTIONS.slice(0, 2), actions: stubActions(), scope: 'all', unitName: 'Loja Teste', showTechnical: false });
  for (const label of ['Categoria', 'Unidade', 'Preço', 'Situação', 'Ação']) assert.match(closed, new RegExp(`data-label="${label}"`), label);
  assert.match(closed, /ifo-cardrows/); assert.match(closed, /1 adicional indisponível/);
  assert.ok(!/<details class="ifo-options" open/.test(closed));
  const opened = render(mod.AvailabilityTable, { items: WITH_OPTIONS.slice(0, 2), actions: stubActions(), scope: 'all', unitName: 'Loja Teste', showTechnical: false, openOptions: true });
  assert.equal((opened.match(/<details class="ifo-options" open/g) || []).length, 1);               // só o produto que TEM adicional indisponível abre
  assert.ok(!/-0000-4000-8000/.test(outsideDetails(opened)), 'nenhum UUID à vista');
});

test('resultado da operação: avisa que a lista está sendo atualizada e acompanha a rolagem', async () => {
  const { mod, render, stubActions } = await env();
  const view = { ok: true, tone: 'ok', title: 'Reativado e confirmado', message: 'ok', remaining: [], propagation: null, technical: null, name: 'Espaguete' };
  const last = { key: 'item:x', target: { kind: 'item', id: 'x', action: 'reactivate', name: 'Espaguete' }, view };
  const refreshing = render(mod.ActionResultCard, { actions: { ...stubActions(), last, refreshing: true }, showTechnical: false });
  assert.match(refreshing, /Atualizando a lista e os números a partir do iFood/); assert.match(refreshing, /ifo-result-sticky/);
  assert.ok(!/Atualizando a lista/.test(render(mod.ActionResultCard, { actions: { ...stubActions(), last, refreshing: false }, showTechnical: false })));
});

test('página Cardápio: uma seção por categoria (ordem do iFood, vazias incluídas), categoria pausada sinalizada, criação recolhida', async () => {
  const { page } = await env();
  const markup = page('IFoodMenuPage');
  const order = ['Pratos', 'Bebidas', 'Sobremesas', 'Categoria vazia'].map((name) => markup.indexOf(`<strong>${name}</strong>`));
  assert.ok(order.every((n) => n > -1) && order.every((n, i) => i === 0 || n > order[i - 1]), 'ordem das categorias');
  assert.match(markup, /Categoria pausada/); assert.match(markup, /Nenhum produto nesta categoria/); assert.match(markup, /2 produto\(s\)/);
  assert.match(markup, /aria-label="Situação"/); assert.match(markup, /Todos \(6\)/);
  assert.match(markup, /<details class="access-table-card ifo-block ifo-collapsible">\s*<summary><strong>Criar e editar categorias, itens e adicionais/);
  assert.match(markup, /Categorias/); assert.match(markup, /Itens e adicionais/);               // abas do painel embutido
  assert.ok(!/Preço e disponibilidade|Cenários de erro|Lotes/.test(markup), 'o cardápio não traz os cenários de homologação');
  assert.ok(!/-0000-4000-8000/.test(outsideDetails(markup)));
});

test('página Gestão da Loja: situação operacional e somente o módulo de horários/interrupções', async () => {
  const { page } = await env();
  const markup = page('IFoodStorePage', { overview: { merchantId: MERCHANT, details: { name: 'Loja Teste' }, status: [{ operation: 'DELIVERY', state: { state: 'OK' } }], warnings: [],
    storeReasons: [{ code: 'STORE_INTERRUPTION', kind: 'temporary', scope: 'store', label: 'Loja com interrupção programada/ativa', start: 'a', end: 'b' }] } });
  assert.match(markup, /Situação da loja/); assert.match(markup, /interrupção programada/); assert.match(markup, /DELIVERY OK/);
  assert.match(markup, /Horários de funcionamento e interrupções/);
  assert.ok(!/role="tablist"/.test(markup), 'seção única: sem barra de abas');
  assert.ok(!/Categorias|Cenários de erro|Idiomas/.test(markup));
});

test('página Homologação iFood: todos os cenários e exclusiva da administração', async () => {
  const { page } = await env();
  const markup = page('IFoodHomologationPage');
  for (const label of ['Estado e travas', 'Categorias', 'Itens e adicionais', 'Preço e disponibilidade', 'Idiomas', 'Lotes', 'Cenários de erro', 'Merchant', 'Registro e evidências']) assert.match(markup, new RegExp(label), label);
  assert.match(markup, /Relógio:/);
  const denied = page('IFoodHomologationPage', { canSeeTechnical: false });
  assert.match(denied, /exclusiva de administradores/); assert.ok(!/Cenários de erro|Relógio/.test(denied));
  assert.match(page('IFoodHomologationPage', { status: { configured: false } }), /Configure as credenciais/);
});

test('página Integrações: conexão, travas (sem roteiro de vídeos), catálogos, diagnóstico e leitura técnica recolhida', async () => {
  const { page } = await env();
  const markup = page('IFoodIntegrationsPage');
  assert.match(markup, /Testar conexão novamente/); assert.match(markup, /Credenciais configuradas/); assert.match(markup, /Autenticado/);
  assert.match(markup, /Travas de segurança das escritas/); assert.match(markup, /Escritas liberadas somente para a loja de teste/); assert.ok(!/Roteiro sugerido/.test(markup));
  assert.match(markup, /Catálogos disponíveis/); assert.match(markup, /Diagnosticar leitura do catálogo/); assert.match(markup, /Disponibilidade do catálogo/);
  assert.match(markup, /<details class="access-table-card ifo-block ifo-collapsible"[^>]*>\s*<summary><strong>Leitura técnica do catálogo/);
  assert.ok(!/-0000-4000-8000/.test(markup), 'a tabela técnica só é montada quando o operador abre a seção');
  assert.ok(!/accessToken|clientSecret|Bearer/i.test(markup));
});
