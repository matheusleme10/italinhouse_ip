// Testes (node --test) da navegação agrupada, da configuração central de temas por marca e da chave de funcionalidade da Forneria.
// Garantem que nada some do menu, que a identidade atual das marcas foi preservada e que desligar a Forneria só a esconde.
process.env.TZ = 'America/Sao_Paulo';

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import { ADMIN_TABS, FRANCHISE_TABS } from '../../src/constants.js';
import { BRANDS, brandById, identifyBrand } from '../../src/utils/brands.js';
import * as themes from '../../src/config/brand-themes.js';
import * as features from '../../src/config/features.js';
import { ADMIN_NAV_GROUPS, groupOfTab, navGroups } from '../../src/utils/nav-groups.js';

const EXTRA = [{ id: 'users', label: 'Usuários e Acessos', icon: 'access' }];
const adminTabs = [...ADMIN_TABS, ...EXTRA];
const labels = (group) => group.tabs.map((tab) => tab.label);

// ------------------------------------------------------------------ navegação
test('menu do administrador: quatro grupos na ordem pedida, com os itens certos', () => {
  const groups = navGroups({ tabs: adminTabs, role: 'admin' });
  assert.deepEqual(groups.map((g) => g.label), ['Visão geral', 'Monitoramento', 'Gestão iFood (API)', 'Administração']);
  assert.deepEqual(labels(groups[0]), ['Dashboard']);
  assert.deepEqual(labels(groups[1]).slice(0, 6), ['Categorias', 'Itens Pausados', 'Ranking', 'Potencial', 'Central de Alertas', 'Avisos']);
  assert.deepEqual(labels(groups[2]), ['Cardápio', 'Disponibilidade', 'Gestão da Loja']);
  assert.deepEqual(labels(groups[3]), ['Atualizar Dados', 'Logs de Acesso e Auditoria', 'Usuários e Acessos', 'Integrações', 'Homologação iFood']);
});

test('nada some do menu: toda aba aparece exatamente uma vez e Categorias e Itens Pausados seguem separadas', () => {
  const groups = navGroups({ tabs: adminTabs, role: 'admin' });
  const ids = groups.flatMap((g) => g.tabs.map((t) => t.id));
  assert.equal(new Set(ids).size, ids.length);
  assert.deepEqual([...ids].sort(), adminTabs.map((t) => t.id).sort());
  assert.ok(ids.includes('cats') && ids.includes('items') && ids.includes('rank') && ids.includes('revenue') && ids.includes('alerts'));
  assert.ok(!groups.some((g) => g.id === 'other'));
  assert.equal(groupOfTab('ifood-homolog', groups), 'admin'); assert.equal(groupOfTab('ifood-avail', groups), 'ifood'); assert.equal(groupOfTab('cats', groups), 'monitoring');
  // uma aba nova ainda não classificada cai em "Outros", nunca desaparece
  const extra = navGroups({ tabs: [...adminTabs, { id: 'nova', label: 'Nova', icon: 'item' }], role: 'admin' });
  assert.equal(extra.at(-1).label, 'Outros'); assert.deepEqual(labels(extra.at(-1)), ['Nova']);
  assert.equal(ADMIN_NAV_GROUPS.flatMap((g) => g.tabs).filter((id) => id === 'ifood-integ').length, 1);
});

test('franqueado continua com a lista simples (sem grupos) e com as mesmas abas', () => {
  const groups = navGroups({ tabs: FRANCHISE_TABS, role: 'franchise' });
  assert.equal(groups.length, 1); assert.equal(groups[0].label, '');
  assert.deepEqual(groups[0].tabs.map((t) => t.id), FRANCHISE_TABS.map((t) => t.id));
});

// ------------------------------------------------------------------ Forneria por configuração
test('chave da Forneria: padrão ligado; "false" só esconde a entrada e a rota, nunca apaga a aba', () => {
  for (const value of [undefined, null, '', '  ', 'true', '1', 'sim', 'qualquer-coisa']) assert.equal(features.parseFlag(value, true), true, String(value));
  for (const value of ['false', 'FALSE', '0', 'off', 'não', 'nao', 'desligado']) assert.equal(features.parseFlag(value, true), false, value);
  assert.equal(features.readFeatures({}).forneria, true);
  assert.equal(features.readFeatures({ VITE_FEATURE_FORNERIA: 'false' }).forneria, false);
  assert.equal(features.FEATURES.forneria, true);                                                         // sem variável de ambiente nada muda
  const off = features.readFeatures({ VITE_FEATURE_FORNERIA: 'false' });
  assert.equal(features.tabEnabled('forneria', off), false); assert.equal(features.tabEnabled('forneria'), true);
  for (const id of ['cats', 'items', 'rank', 'revenue', 'alerts', 'ifood-homolog']) assert.equal(features.tabEnabled(id, off), true, id);
  const hidden = navGroups({ tabs: adminTabs, role: 'admin', features: off });
  assert.ok(!hidden.flatMap((g) => g.tabs).some((t) => t.id === 'forneria'));
  assert.equal(hidden.flatMap((g) => g.tabs).length, adminTabs.length - 1);
  assert.ok(ADMIN_TABS.some((t) => t.id === 'forneria') && FRANCHISE_TABS.some((t) => t.id === 'forneria'));    // a aba continua definida
  assert.ok(!navGroups({ tabs: FRANCHISE_TABS, role: 'franchise', features: off })[0].tabs.some((t) => t.id === 'forneria'));
});

// ------------------------------------------------------------------ temas por marca
test('identidade das marcas preservada: mesmas cores e textos de antes, agora numa configuração central', () => {
  assert.deepEqual(BRANDS.map((b) => [b.id, b.name, b.color, b.soft]), [
    ['ital', 'Ital in House', '#C8102E', '#FFF0F2'], ['caipira', 'Fast Food Caipira', '#E76F19', '#FFF3E8'],
    ['city', 'City Burger', '#1769E0', '#EAF2FF'], ['green', 'Green', '#16845B', '#E9F8F1']]);
  assert.strictEqual(BRANDS, themes.BRAND_THEMES);
  for (const brand of BRANDS) { for (const key of ['short', 'description', 'match']) assert.ok(brand[key], `${brand.id}.${key}`); }
  assert.equal(brandById('city').name, 'City Burger'); assert.equal(brandById('inexistente').id, 'ital'); assert.equal(brandById().id, 'ital');
  for (const [store, brand] of [['City Burger Centro', 'city'], ['Burger Sul', 'city'], ['Green Shopping', 'green'], ['Salada Norte', 'green'], ['Fast Food Caipira Leste', 'caipira'],
    ['Boiadeiro', 'caipira'], ['Ital in House Oeste', 'ital'], ['', 'ital'], ['Loja qualquer', 'ital']]) assert.equal(identifyBrand(store), brand, store);
});

test('tema → variáveis CSS: sem marca nada é aplicado; com marca vêm cor, tom suave, tom forte e contraste', () => {
  assert.equal(themes.brandThemeVars(null), undefined); assert.equal(themes.brandThemeVars(undefined), undefined);
  const city = themes.brandThemeVars(themes.getBrandTheme('city'));
  assert.equal(city['--portal-accent'], '#1769E0'); assert.equal(city['--portal-accent-soft'], '#EAF2FF'); assert.equal(city['--portal-accent-contrast'], '#FFFFFF');
  assert.match(city['--portal-accent-strong'], /^#[0-9A-F]{6}$/); assert.notEqual(city['--portal-accent-strong'], city['--portal-accent']);
  assert.equal(city['--brand-mark-from'], '#1769E0'); assert.equal(city['--brand-mark-to'], city['--portal-accent-strong']);
  const ital = themes.brandThemeVars(themes.getBrandTheme('ital'));
  assert.equal(ital['--portal-accent'], '#C8102E'); assert.ok(!('--brand-mark-from' in ital), 'Ital mantém o monograma vermelho atual');
  for (const brand of BRANDS) {
    const vars = themes.brandThemeVars(brand);
    assert.ok(vars['--portal-accent'] === brand.color && vars['--portal-accent-soft'] === brand.soft, brand.id);
    const lum = (hex) => { const n = parseInt(hex.slice(1), 16); return 0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255); };
    assert.ok(lum(vars['--portal-accent-strong']) < lum(vars['--portal-accent']), `${brand.id}: tom forte mais escuro`);
  }
  assert.equal(themes.shade('#FFFFFF', -0.5), '#808080'); assert.equal(themes.shade('#000000', 0.5), '#808080'); assert.equal(themes.shade('nope', -0.2), 'nope');
});

test('contexto do menu: nome da marca + unidade; sem marca, o título padrão do portal', () => {
  const none = themes.brandLockup(null, 'Qualquer');
  assert.deepEqual([none.title, none.subtitle, none.mark.text, none.themed], ['Operação', 'Portal de Itens Pausados x Ativos', 'IH', false]);
  const caipira = themes.brandLockup(themes.getBrandTheme('caipira'), 'Caipira Centro');
  assert.deepEqual([caipira.title, caipira.subtitle, caipira.mark.text, caipira.themed], ['Fast Food Caipira', 'Caipira Centro', 'FC', true]);
  assert.equal(themes.brandLockup(themes.getBrandTheme('green')).subtitle, 'Portal de Itens Pausados x Ativos');
});

// ------------------------------------------------------------------ render do menu
async function load(contents) {
  const base = resolve('node_modules/.ifood-homologation-tests');
  mkdirSync(base, { recursive: true });
  const dir = mkdtempSync(join(base, 'n-'));
  const out = join(dir, 'bundle.mjs');
  await build({ stdin: { contents, resolveDir: resolve('.'), loader: 'jsx' }, bundle: true, format: 'esm', platform: 'node', outfile: out, jsx: 'automatic', logLevel: 'silent',
    loader: { '.jsx': 'jsx' }, external: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'],
    banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  return import(pathToFileURL(out).href);
}

test('PortalHeader: grupos com título, item ativo marcado, tema da marca no topo e franqueado sem grupos', async () => {
  const { PortalHeader } = await load("export { PortalHeader } from './src/components/layout/PortalHeader.jsx';");
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (props) => renderToStaticMarkup(React.createElement(PortalHeader, { tab: 'ifood-avail', onTabChange() {}, all: [], lastDate: '2026-12-03', shift: 'Almoço', role: 'admin', onLogout() {}, ...props }));

  const admin = render({ extraTabs: EXTRA });
  for (const title of ['Visão geral', 'Monitoramento', 'Gestão iFood (API)', 'Administração']) assert.ok(admin.includes(`class="sidebar-group-title" aria-hidden="true">${title}</span>`), title);
  for (const label of ['Dashboard', 'Categorias', 'Itens Pausados', 'Ranking', 'Potencial', 'Central de Alertas', 'Cardápio', 'Disponibilidade', 'Gestão da Loja', 'Atualizar Dados',
    'Logs de Acesso e Auditoria', 'Integrações', 'Homologação iFood', 'Usuários e Acessos', 'Forneria']) assert.ok(admin.includes(`<span>${label}</span>`), label);
  assert.equal((admin.match(/aria-current="page"/g) || []).length, 1); assert.match(admin, /sidebar-nav-item active"[^>]*aria-current="page"[^>]*><svg[\s\S]*?<span>Disponibilidade<\/span>/);
  assert.match(admin, /<strong>Operação<\/strong>/); assert.match(admin, />IH</);                          // identidade padrão preservada

  const city = render({ brand: themes.getBrandTheme('city'), context: { brandId: 'city', store: 'City Burger Centro' }, role: 'franchise', tab: 'dash' });
  assert.match(city, /<strong>City Burger<\/strong><small>City Burger Centro<\/small>/); assert.match(city, /ih-monogram-brand[^>]*>CB</);
  assert.ok(!/sidebar-group-title/.test(city), 'franqueado: lista simples');
  assert.match(city, /<span>Minha Unidade<\/span>/); assert.match(city, /<span>Forneria<\/span>/);
});
