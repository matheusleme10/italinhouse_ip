// Testes (node --test) da agenda de disponibilidade do produto (`item.shifts`): regras de validação iguais às do servidor, corpo do PATCH
// com SOMENTE `shifts` (nenhum campo da tela vaza), desfechos nunca "sucesso" só pelo HTTP 200, evidências, e a tela nos detalhes do
// produto (somente administração edita; detalhes técnicos recolhidos). Sem rede nem navegador.
process.env.TZ = 'America/Sao_Paulo';

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

import { CONFIRM_HEADER } from '../../src/utils/ifood-homologation.js';
import * as sc from '../../src/utils/ifood-schedule.js';

const MERCHANT = '6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b';
const ITEM = 'aaaaaaaa-0000-4000-8000-000000000001';
const DAYS = sc.DAY_KEYS;
const days = (...on) => Object.fromEntries(DAYS.map((d) => [d, on.includes(d)]));
const WEEKDAYS = days('monday', 'tuesday', 'wednesday', 'thursday', 'friday');
const WEEKEND = days('saturday', 'sunday');
const shift = (startTime = '11:00', endTime = '15:00', on = WEEKDAYS) => ({ startTime, endTime, ...on });
const row = (key, startTime = '11:00', endTime = '15:00', on = WEEKDAYS) => ({ key, startTime, endTime, ...on });

function fakeFetch(reply) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method, headers: options.headers || {}, body: options.body });
    return { ok: reply.status < 400, status: reply.status, headers: { get: () => null }, json: async () => reply.json };
  };
  return calls;
}

// ------------------------------------------------------------------ dados: leitura e comparação
test('agenda lida do iFood: normaliza sem inventar nada (ordem e segundos "00" tolerados; formato desconhecido vira "não informada")', () => {
  assert.equal(sc.normalizeShifts(undefined), null); assert.equal(sc.normalizeShifts('x'), null);
  assert.deepEqual(sc.normalizeShifts([]), []);
  assert.deepEqual(sc.normalizeShifts([{ startTime: '11:00:00', endTime: '15:00:00', ...WEEKDAYS }]), [shift()]);
  assert.equal(sc.normalizeShifts([{ startTime: '11:00:30', endTime: '15:00', ...WEEKDAYS }]), null);
  assert.equal(sc.normalizeShifts([null]), null);
  assert.equal(sc.normalizeShifts([{ startTime: '11:00', endTime: '15:00', monday: true }])[0].tuesday, false);   // dia ausente = false
  assert.ok(sc.shiftsEqual([shift('18:00', '22:00', WEEKEND), shift()], [shift(), shift('18:00', '22:00', WEEKEND)]));
  assert.ok(!sc.shiftsEqual([shift()], [shift('11:00', '16:00')]) && !sc.shiftsEqual(null, []));
});

test('resumo e texto: dias consecutivos agrupados, "não informada" só quando o campo não veio', () => {
  assert.equal(sc.describeDays(days(...DAYS)), 'Todos os dias');
  assert.equal(sc.describeDays(WEEKDAYS), 'Seg a Sex');
  assert.equal(sc.describeDays(WEEKEND), 'Sáb e Dom');
  assert.equal(sc.describeDays(days('monday', 'wednesday', 'friday')), 'Seg, Qua, Sex');
  assert.equal(sc.describeDays(days('tuesday', 'wednesday', 'thursday', 'sunday')), 'Ter a Qui, Dom');
  assert.equal(sc.describeDays(days()), 'Nenhum dia');
  assert.equal(sc.describeShift(shift()), 'Seg a Sex · 11:00 às 15:00');
  assert.deepEqual(sc.scheduleSummary(null), { label: 'Agenda não informada', tone: 'muted', count: null });
  assert.deepEqual(sc.scheduleSummary([]), { label: 'Sem agenda', tone: 'muted', count: 0 });
  assert.deepEqual([sc.scheduleSummary([shift()]).label, sc.scheduleSummary([shift(), shift('18:00', '22:00')]).label], ['1 turno', '2 turnos']);
});

// ------------------------------------------------------------------ validação (as mesmas regras do servidor)
const CASES = [
  ['início vazio', [row('a', '', '15:00')], 'a', 'startTime'],
  ['fim vazio', [row('a', '11:00', '')], 'a', 'endTime'],
  ['fim igual ao início', [row('a', '15:00', '15:00')], 'a', 'endTime'],
  ['passa da meia-noite', [row('a', '22:00', '02:00')], 'a', 'endTime'],
  ['nenhum dia marcado', [row('a', '11:00', '15:00', days())], 'a', 'days'],
  ['sobreposição no mesmo dia', [row('a', '11:00', '15:00'), row('b', '14:00', '16:00')], 'b', 'startTime'],
];
for (const [name, draft, key, field] of CASES) {
  test(`validação local recusa: ${name}`, () => {
    const check = sc.validateDraft(draft);
    assert.equal(check.ok, false); assert.ok(check.rows[key]?.[field], `${key}.${field}`);
  });
}

test('validação local aceita: turnos encostados, mesmo horário em dias diferentes e o valor de exemplo do iFood', () => {
  assert.ok(sc.validateDraft([row('a', '11:00', '15:00'), row('b', '15:00', '18:00'), row('c', '11:00', '15:00', WEEKEND)]).ok);
  assert.ok(sc.validateDraft(sc.sampleDraft()).ok);
  assert.deepEqual(sc.OFFICIAL_SAMPLE, { startTime: '00:00', endTime: '23:59', ...days(...DAYS) });
});

test('validação local recusa lista vazia e mais turnos que o limite do portal', () => {
  assert.equal(sc.validateDraft([]).ok, false); assert.ok(sc.validateDraft([]).general.length);
  const many = Array.from({ length: sc.MAX_SHIFTS + 1 }, (_, i) => row(`k${i}`, '01:00', '02:00', days(DAYS[i % 7])));
  assert.equal(sc.validateDraft(many).ok, false); assert.ok(sc.validateDraft(many).general[0].includes(String(sc.MAX_SHIFTS)));
});

test('edição do rascunho: nunca passa do limite, nunca fica sem turno (limpar a agenda não é documentado) e alterna dias', () => {
  let draft = sc.toDraft([]);
  assert.equal(draft.length, 1);
  assert.equal(sc.removeRow(draft, draft[0].key).length, 1);
  for (let i = 0; i < sc.MAX_SHIFTS + 3; i += 1) draft = sc.addRow(draft);
  assert.equal(draft.length, sc.MAX_SHIFTS);
  const first = draft[0];
  assert.equal(sc.toggleDay(draft, first.key, 'monday')[0].monday, !first.monday);
  assert.equal(sc.patchRow(draft, first.key, { startTime: '09:30' })[0].startTime, '09:30');
  assert.equal(sc.removeRow(draft, first.key).length, sc.MAX_SHIFTS - 1);
  const keys = new Set(draft.map((r) => r.key)); assert.equal(keys.size, draft.length);
});

// ------------------------------------------------------------------ corpo e chamada
test('o corpo enviado tem SOMENTE `shifts` com os 9 campos do contrato (nenhum campo local da tela)', () => {
  const body = sc.buildBody([row('local-key-1'), row('local-key-2', '18:00', '23:59', WEEKEND)]);
  assert.deepEqual(Object.keys(body), ['shifts']);
  for (const entry of body.shifts) assert.deepEqual(Object.keys(entry).sort(), ['endTime', 'startTime', ...DAYS].sort());
  assert.deepEqual(body.shifts[0], shift()); assert.ok(!JSON.stringify(body).includes('local-key'));
});

test('salvar chama o PATCH da agenda do item com o cabeçalho de confirmação da loja e o corpo só com shifts', async () => {
  const calls = fakeFetch({ status: 200, json: { outcome: 'confirmed', ok: true } });
  await sc.saveSchedule(MERCHANT, ITEM, [row('x')]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'PATCH');
  assert.equal(calls[0].url, `/api/ifood/official/homologation/merchants/${MERCHANT}/items/${ITEM}/schedule`);
  assert.equal(calls[0].headers[CONFIRM_HEADER], MERCHANT);
  assert.deepEqual(JSON.parse(calls[0].body), { shifts: [shift()] });
});

// ------------------------------------------------------------------ desfecho e evidência
const target = sc.scheduleTarget({ id: ITEM, name: 'Parmegiana' });
const ok200 = (data) => ({ ok: true, status: 200, data });

test('desfecho: confirmado/nada a alterar são sucesso; não confirmado, não verificado e campos alterados nunca', () => {
  const confirmed = sc.interpretSchedule(ok200({ outcome: 'confirmed', ok: true, tone: 'ok', message: 'm', integrity: { ok: true, changed: [] } }), target);
  assert.deepEqual([confirmed.ok, confirmed.tone, confirmed.title], [true, 'ok', 'Agenda salva e confirmada']);
  assert.equal(sc.interpretSchedule(ok200({ outcome: 'unchanged', ok: true }), target).ok, true);
  const slow = sc.interpretSchedule(ok200({ outcome: 'not_confirmed', ok: false, tone: 'bad' }), target);
  assert.deepEqual([slow.ok, slow.tone, slow.title], [false, 'bad', 'Agenda não confirmada']);
  assert.deepEqual([sc.interpretSchedule(ok200({ outcome: 'unverified', ok: false }), target).ok, sc.interpretSchedule(ok200({ outcome: 'unverified', ok: false }), target).tone], [false, 'warn']);
  const altered = sc.interpretSchedule(ok200({ outcome: 'altered', ok: false, integrity: { ok: false, changed: ['item.price'] } }), target);
  assert.deepEqual([altered.ok, altered.tone], [false, 'bad']); assert.deepEqual(altered.integrity.changed, ['item.price']);
});

test('recusa do portal (validação, trava) vira "Agenda não salva" com a mensagem em português e sem detalhes técnicos de envio', () => {
  const refused = sc.interpretSchedule({ ok: false, status: 403, data: { detail: { code: 'not_allowed', message: 'Escritas só são permitidas na loja de teste configurada.' } } }, target);
  assert.deepEqual([refused.ok, refused.tone, refused.title], [false, 'bad', 'Agenda não salva']);
  assert.match(refused.message, /Operação bloqueada pelo portal/); assert.equal(refused.technical, null);
  const invalid = sc.interpretSchedule({ ok: false, status: 422, data: { detail: { code: 'validation', message: 'x', fields: { 'shifts[0].endTime': 'O fim deve ser depois do início' } } } }, target);
  assert.match(invalid.message, /shifts\[0\]\.endTime: O fim deve ser depois do início/);
});

test('evidência: o registro nasce do resultado REAL (HTTP 200 com agenda não confirmada é erro) e guarda o que foi enviado', () => {
  const technical = { sent: { shifts: [shift()] }, operation: { opId: 'op-1', upstreamStatus: 200, durationMs: 31 }, verification: { confirmed: false, verdict: 'not_confirmed' } };
  const bad = sc.scheduleLogEntry(target, [row('x')], ok200({ outcome: 'not_confirmed', ok: false, message: 'não confirmou', technical }), new Date('2026-12-03T15:00:00Z'));
  assert.equal(bad.ok, false); assert.equal(bad.kind, 'not_confirmed'); assert.equal(bad.opId, 'op-1'); assert.deepEqual(bad.request, { shifts: [shift()] });
  assert.match(bad.title, /Agenda de «Parmegiana» \(1 turno\)/);
  const good = sc.scheduleLogEntry(target, [row('x')], ok200({ outcome: 'confirmed', ok: true, message: 'ok', technical, integrity: { ok: true, changed: [] } }));
  assert.equal(good.ok, true); assert.deepEqual(good.response.integrity, { ok: true, changed: [] });
  const refused = sc.scheduleLogEntry(target, [row('x')], { ok: false, status: 403, data: { detail: { code: 'not_allowed', message: 'bloqueado' } } });
  assert.equal(refused.ok, false); assert.deepEqual(refused.request, { shifts: [shift()] });
});

// ------------------------------------------------------------------ telas
async function load(contents) {
  const base = resolve('node_modules/.ifood-homologation-tests');
  mkdirSync(base, { recursive: true });
  const dir = mkdtempSync(join(base, 'sch-'));
  const out = join(dir, 'bundle.mjs');
  await build({ stdin: { contents, resolveDir: resolve('.'), loader: 'jsx' }, bundle: true, format: 'esm', platform: 'node', outfile: out, jsx: 'automatic', logLevel: 'silent',
    loader: { '.jsx': 'jsx' }, external: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'],
    banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" } });
  return import(pathToFileURL(out).href);
}

async function env() {
  const mod = await load(`
    export { IFoodContext } from './src/pages/ifood/IFoodContext.js';
    export { IFoodMenuPage } from './src/pages/ifood/IFoodMenuPage.jsx';
    export { MenuByCategory } from './src/components/ifood/MenuByCategory.jsx';
    export { ScheduleCell, ScheduleConfirm, ScheduleResultCard } from './src/components/ifood/ScheduleEditor.jsx';
  `);
  const { renderToStaticMarkup } = await import(pathToFileURL(resolve('node_modules/react-dom/server.js')).href);
  const React = (await import(pathToFileURL(resolve('node_modules/react/index.js')).href)).default;
  const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));
  const editor = (extra = {}) => ({ editing: null, confirming: false, running: false, refreshing: false, last: null, canWrite: true, open() {}, close() {}, update() {},
    requestSave() {}, cancelConfirm() {}, confirm() {}, dismissLast() {}, ...extra });
  const editing = (shifts, original = shifts, extra = {}) => ({ id: ITEM, name: 'Parmegiana', draft: sc.toDraft(shifts), original, loading: false, note: '', ...extra });
  return { mod, render, React, editor, editing };
}

const product = (extra = {}) => ({ id: ITEM, productId: 'p-1', name: 'Parmegiana', price: 39.9, availability: 'available', optionGroups: [], shifts: null, ...extra });
const outsideDetails = (markup) => markup.replace(/<details[\s\S]*?<\/details>/g, '');

test('produto: todos veem a agenda; só a administração com escrita liberada edita (botão desabilitado e explicado quando bloqueado)', async () => {
  const { mod, render, editor } = await env();
  const two = [shift(), shift('18:00', '23:00', WEEKEND)];
  const view = render(mod.ScheduleCell, { item: product({ shifts: two }), editor: null, canEdit: false });
  assert.match(view, /2 turnos/); assert.match(view, /Seg a Sex · 11:00 às 15:00/); assert.match(view, /Sáb e Dom · 18:00 às 23:00/);
  assert.ok(!/Editar agenda/.test(view));
  assert.match(render(mod.ScheduleCell, { item: product({ shifts: null }), canEdit: false }), /Agenda não informada[\s\S]*não informou a agenda/);
  assert.match(render(mod.ScheduleCell, { item: product({ shifts: [] }), canEdit: false }), /Sem agenda[\s\S]*não restringe a venda/);
  const admin = render(mod.ScheduleCell, { item: product({ shifts: two }), editor: editor(), canEdit: true });
  assert.match(admin, /<button type="button" class="ifo-secondary ifo-act-btn"[^>]*>Editar agenda<\/button>/); assert.ok(!/disabled=""[^>]*>Editar agenda/.test(admin));
  const blocked = render(mod.ScheduleCell, { item: product({ shifts: two }), editor: editor({ canWrite: false }), canEdit: true });
  assert.match(blocked, /disabled=""[^>]*title="Escritas bloqueadas neste ambiente[^"]*">Editar agenda/);
  assert.ok(!/Editar agenda/.test(render(mod.ScheduleCell, { item: product({ id: null, shifts: two }), editor: editor(), canEdit: true })), 'sem id do item não há como editar');
});

test('editor: turnos com início, fim e sete dias; mensagens de erro junto ao turno; salvar só com alteração válida; nada técnico à vista', async () => {
  const { mod, render, editor, editing } = await env();
  const current = [shift(), shift('18:00', '23:00', WEEKEND)];
  const form = render(mod.ScheduleCell, { item: product({ shifts: current }), editor: editor({ editing: editing(current) }), canEdit: true });
  assert.match(form, /data-testid="schedule-form"/); assert.match(form, /Turno 1/); assert.match(form, /Turno 2/);
  assert.equal((form.match(/type="time"/g) || []).length, 4); assert.equal((form.match(/type="checkbox"/g) || []).length, 14);
  assert.match(form, /value="11:00"/); assert.match(form, /value="23:00"/);
  assert.match(form, /disabled=""[^>]*>Salvar agenda<\/button>/, 'sem alteração: salvar desabilitado');
  assert.ok(!/Editar agenda/.test(form), 'durante a edição o botão de abrir some');
  assert.match(form, /não passam da meia-noite|Turnos não passam da meia-noite/); assert.match(form, /remover a agenda inteira/);
  const changed = render(mod.ScheduleCell, { item: product({ shifts: current }), editor: editor({ editing: editing([shift('11:00', '16:00'), current[1]], current) }), canEdit: true });
  assert.ok(!/disabled=""[^>]*>Salvar agenda<\/button>/.test(changed), 'alterado e válido: pode salvar');
  const invalid = render(mod.ScheduleCell, { item: product({ shifts: current }), editor: editor({ editing: editing([shift('11:00', '15:00'), shift('14:00', '16:00')], current) }), canEdit: true });
  assert.match(invalid, /Sobrepõe outro turno de/); assert.match(invalid, /disabled=""[^>]*>Salvar agenda<\/button>/);
  const single = render(mod.ScheduleCell, { item: product(), editor: editor({ editing: editing([shift()], null) }), canEdit: true });
  assert.match(single, /disabled=""[^>]*>Remover turno/, 'sempre resta ao menos um turno');
  assert.ok(!/ITEM_|statusByCatalog|PATCH|HTTP|-0000-4000-8000/.test(outsideDetails(form)));
  const loading = render(mod.ScheduleCell, { item: product(), editor: editor({ editing: editing([shift()], null, { loading: true }) }), canEdit: true });
  assert.match(loading, /Lendo a agenda atual no iFood/); assert.match(loading, /<fieldset[^>]*disabled=""/);
  assert.match(render(mod.ScheduleCell, { item: product(), editor: editor({ editing: editing([shift()], null, { note: 'A agenda foi atualizada com a leitura do iFood feita agora.' }) }), canEdit: true }), /atualizada com a leitura do iFood/);
});

test('confirmação: mostra loja, agenda atual e nova, avisa que só a agenda é enviada; fechada fora do passo de confirmar', async () => {
  const { mod, render, editor, editing } = await env();
  const current = [shift()];
  assert.equal(render(mod.ScheduleConfirm, { editor: editor({ editing: editing(current), confirming: false }), merchantName: 'Loja Teste' }), '');
  assert.equal(render(mod.ScheduleConfirm, { editor: editor({ editing: null, confirming: true }), merchantName: 'Loja Teste' }), '');
  const dialog = render(mod.ScheduleConfirm, { editor: editor({ editing: editing([shift('11:00', '16:00')], current), confirming: true }), merchantName: 'Loja Teste' });
  assert.match(dialog, /role="dialog"/); assert.match(dialog, /Salvar a agenda de «Parmegiana»\?/); assert.match(dialog, /Loja Teste/);
  assert.match(dialog, /Seg a Sex · 11:00 às 15:00/); assert.match(dialog, /Seg a Sex · 11:00 às 16:00/);
  assert.match(dialog, /somente a agenda/); assert.match(dialog, /preço, situação e adicionais não são enviados/); assert.match(dialog, /auditoria/);
  assert.match(render(mod.ScheduleConfirm, { editor: editor({ editing: editing([shift()], null), confirming: true }), merchantName: 'Loja' }), /Não informada pelo iFood/);
  assert.match(render(mod.ScheduleConfirm, { editor: editor({ editing: editing([shift()], []), confirming: true }), merchantName: 'Loja' }), /Sem agenda/);
});

test('resultado: tom por desfecho, tempo da leitura posterior, integridade dos demais campos; técnico só para a administração e recolhido', async () => {
  const { mod, render, editor } = await env();
  const last = (view) => ({ key: ITEM, target, at: '15:00:00', view: { ok: true, tone: 'ok', title: 'Agenda salva e confirmada', message: 'Agenda salva.', name: 'Parmegiana', before: { shifts: null },
    after: { shifts: [shift()] }, integrity: { ok: true, changed: [] }, propagation: { confirmed: true, withinLimit: true, propagationMs: 410, limitMs: 2000 },
    technical: { sent: { shifts: [shift()] }, operation: { opId: 'op-9' }, verification: null }, ...view } });
  const ok = render(mod.ScheduleResultCard, { editor: editor({ last: last({}) }), showTechnical: true });
  assert.match(ok, /ifo-result-sticky ifo-result-ok/); assert.match(ok, /role="status"/); assert.match(ok, /410 ms — dentro do limite de 2 s/);
  assert.match(ok, /sem alteração entre a leitura anterior e a posterior/); assert.match(ok, /Seg a Sex · 11:00 às 15:00/);
  assert.match(ok, /<details>\s*<summary>Detalhes técnicos \(administração\)/); assert.ok(!/<details open/.test(ok)); assert.match(ok, /op-9/);
  assert.ok(!/Detalhes técnicos|op-9/.test(render(mod.ScheduleResultCard, { editor: editor({ last: last({}) }), showTechnical: false })));
  const altered = render(mod.ScheduleResultCard, { editor: editor({ last: last({ ok: false, tone: 'bad', title: 'Agenda confirmada, mas outros campos mudaram', integrity: { ok: false, changed: ['item.price'] } }) }), showTechnical: false });
  assert.match(altered, /ifo-result-bad/); assert.match(altered, /role="alert"/); assert.match(altered, /Campos que mudaram fora da agenda: item\.price/);
  assert.match(render(mod.ScheduleResultCard, { editor: editor({ last: last({}), refreshing: true }), showTechnical: false }), /Atualizando a lista a partir do iFood/);
  assert.equal(render(mod.ScheduleResultCard, { editor: editor({ last: null }) }), '');
});

test('página Cardápio: coluna Agenda em cada produto; administração vê "Editar agenda", operador só consulta; criação continua recolhida', async () => {
  const { mod, render, React } = await env();
  const groups = [{ id: 'c1', name: 'Pratos', status: 'AVAILABLE', total: 2, items: [product({ shifts: [shift()] }), product({ id: 'bbbbbbbb-0000-4000-8000-000000000002', name: 'Lasanha', shifts: null })] }];
  const editor = { editing: null, confirming: false, running: false, refreshing: false, last: null, canWrite: true, open() {}, close() {}, update() {}, requestSave() {}, cancelConfirm() {}, confirm() {}, dismissLast() {} };
  const admin = render(mod.MenuByCategory, { groups, showTechnical: true, schedule: editor });
  assert.match(admin, /<th>Agenda<\/th>/); assert.match(admin, /data-label="Agenda"/); assert.equal((admin.match(/>Editar agenda</g) || []).length, 2);
  const operator = render(mod.MenuByCategory, { groups, showTechnical: false, schedule: editor });
  assert.match(operator, /<th>Agenda<\/th>/); assert.ok(!/Editar agenda/.test(operator)); assert.match(operator, /1 turno/);
  const noEditor = render(mod.MenuByCategory, { groups, showTechnical: true });
  assert.ok(!/Editar agenda/.test(noEditor));
  // a página inteira (hook de verdade, renderização no servidor)
  const SNAPSHOT = { merchantId: MERCHANT, catalog: { catalogId: 'cat-1', statusContext: 'DEFAULT', context: ['DEFAULT'] }, warnings: [], fetchedAt: '2026-12-03T15:00:00+00:00',
    categories: [{ id: 'c1', name: 'Pratos', status: 'AVAILABLE', index: 0 }], items: [{ ...product({ shifts: [shift()] }), categoryId: 'c1', categoryName: 'Pratos', reasons: [] }], summary: {} };
  const ws = { status: { configured: true, writesEnabled: true }, auth: { ok: true }, merchants: [{ id: MERCHANT, name: 'Loja Teste' }], merchantId: MERCHANT, selected: { id: MERCHANT, name: 'Loja Teste' },
    catalogs: [{ catalogId: 'cat-1', context: ['DEFAULT'] }], catalogId: 'cat-1', snapshot: SNAPSHOT, errors: {}, busy: {}, guard: { canWrite: true }, loadCatalog() {}, ensureCatalog() {}, canSeeTechnical: true };
  const page = (extra) => render(({ children }) => React.createElement(mod.IFoodContext.Provider, { value: { ...ws, ...extra } }, children), { children: React.createElement(mod.IFoodMenuPage) });
  const full = page({});
  assert.match(full, /Editar agenda/); assert.match(full, /Seg a Sex · 11:00 às 15:00/); assert.match(full, /Criar e editar categorias, itens e adicionais/);
  assert.ok(!/Editar agenda/.test(page({ canSeeTechnical: false })));
  assert.match(page({ guard: { canWrite: false } }), /disabled=""[^>]*>Editar agenda/);
});
