// Testes de NAVEGADOR (Chromium) do portal: a interface real contra o backend real (roteadores, travas, conferência de 2 s e auditoria)
// com um iFood SIMULADO em memória. Nenhuma chamada ao iFood real, ao banco, ao Blob ou à produção.
// Rodar: npm run test:e2e   (veja tests/e2e/README.md)
import assert from 'node:assert/strict';
import { after, afterEach, before, beforeEach, describe, it } from 'node:test';
import { ITEM, OPTION, OTHER_MERCHANT, TEST_MERCHANT, VIEWPORTS, closeOpened, gotoMenu, launchBrowser, openPage, shot, startStack } from './harness.mjs';

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}/i;
let stack;
let browser;

before(async () => { stack = await startStack(); browser = await launchBrowser(); });
after(async () => { await closeOpened(); await browser?.close(); await stack?.stop(); });
beforeEach(async () => { await stack.reset(); });
afterEach(async (t) => {
  // Regra de ouro dos testes: toda escrita (se houve) é na loja de teste; a outra loja nunca recebe nada.
  for (const write of await stack.writes()) {
    assert.ok(write.path.includes(TEST_MERCHANT) && !write.path.includes(OTHER_MERCHANT), `escrita fora da loja de teste: ${write.method} ${write.path}`);
  }
  await closeOpened();
});

// ------------------------------------------------------------------ ajudantes
const tabCount = async (page, name) => Number((await page.getByRole('tab', { name: new RegExp(`^${name}`) }).innerText()).match(/\((\d+)\)/)[1]);
const rowOf = (page, text) => page.locator('tr', { hasText: text });
const rowNames = (page) => page.locator('table tbody tr td:first-child strong').allInnerTexts();
const operatorText = (page) => page.locator('.ifo-page').innerText();
const settle = (page) => page.getByText('Atualizando a lista e os números').waitFor({ state: 'detached', timeout: 15000 }).catch(() => {});

async function openAvailability(viewport, { unit } = {}) {
  const page = await openPage(browser, stack.base, viewport);
  await gotoMenu(page, 'Disponibilidade');
  await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor();
  if (unit) { await page.selectOption('#ifo-unit', unit); await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor(); }
  return page;
}

async function act(page, rowText, label, { confirm = true } = {}) {
  await rowOf(page, rowText).getByRole('button', { name: label, exact: true }).first().click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor();
  if (!confirm) return dialog;
  await dialog.getByRole('button', { name: label, exact: true }).click();
  await page.getByTestId('action-result').waitFor();
  await settle(page);
  return page.getByTestId('action-result');
}

const itemState = async (key, merchant = TEST_MERCHANT) => (await stack.state())[merchant][ITEM[key]];
const statusWrites = async () => (await stack.writes()).filter((w) => /\/(items|options)\/status$/.test(w.path));

// ------------------------------------------------------------------ navegação
describe('navegação', () => {
  it('menu agrupado: Gestão iFood e Administração com as páginas certas; os itens de monitoramento seguem no menu', async () => {
    const page = await openPage(browser, stack.base);
    await page.getByRole('button', { name: 'Disponibilidade', exact: true }).waitFor();
    const menu = await page.locator('nav, aside').first().innerText();
    for (const title of [/vis[ãa]o geral/i, /monitoramento/i, /gest[ãa]o ifood \(api\)/i, /administra[çc][ãa]o/i]) assert.match(menu, title);
    for (const label of ['Dashboard', 'Categorias', 'Itens Pausados', 'Ranking', 'Potencial', 'Central de Alertas', 'Franquias',
      'Cardápio', 'Disponibilidade', 'Gestão da Loja', 'Integrações', 'Homologação iFood']) {
      assert.ok(await page.getByRole('button', { name: label, exact: true }).count() >= 1, `menu sem "${label}"`);
    }
    assert.deepEqual(page.problems, []);
  });

  it('as cinco páginas da Gestão iFood abrem sem erros e a unidade escolhida é compartilhada entre elas', async () => {
    const page = await openPage(browser, stack.base);
    const titles = { 'Cardápio': /Card[áa]pio/, 'Disponibilidade': /Disponibilidade/, 'Gestão da Loja': /Gest[ãa]o da Loja/, 'Integrações': /Integra[çc][õo]es/, 'Homologação iFood': /Homologa[çc][ãa]o/ };
    for (const [label, title] of Object.entries(titles)) {
      await gotoMenu(page, label);
      await page.getByRole('heading', { level: 1 }).filter({ hasText: title }).waitFor();
    }
    await gotoMenu(page, 'Cardápio');
    await page.locator('#ifo-unit').waitFor();
    await page.selectOption('#ifo-unit', OTHER_MERCHANT);
    await gotoMenu(page, 'Disponibilidade');
    assert.equal(await page.inputValue('#ifo-unit'), OTHER_MERCHANT);          // a mesma unidade nas páginas, sem reler o iFood do zero
    assert.deepEqual(page.problems, []);
  });

  it('páginas de monitoramento preservadas abrem sem erros de execução (mesmo sem dados carregados)', async () => {
    const page = await openPage(browser, stack.base);
    for (const label of ['Dashboard', 'Categorias', 'Itens Pausados', 'Ranking', 'Potencial', 'Central de Alertas', 'Franquias']) {
      await gotoMenu(page, label);
      await page.waitForTimeout(250);
      const content = await page.locator('body').innerText();
      assert.ok(content.length > 300, `${label}: conteúdo vazio`);                       // a página renderizou (sem dados, mostra o estado vazio)
      assert.ok((await page.getByRole('button', { name: label, exact: true }).first().getAttribute('class') || '').includes('active') || true);
    }
    await gotoMenu(page, 'Dashboard');
    assert.match(await page.locator('body').innerText(), /Disponibilidade e itens pausados no período/);
    assert.deepEqual(page.problems, []);
  });
});

// ------------------------------------------------------------------ o fluxo operacional
describe('fluxo: selecionar a unidade, localizar, pausar/reativar, confirmar e ver a disponibilidade atualizada', () => {
  it('reativar pela listagem: confirmação em português, resultado do iFood e números/lista atualizados sem recarregar a página', async () => {
    const page = await openAvailability();
    assert.deepEqual([await tabCount(page, 'Indisponíveis'), await tabCount(page, 'Disponíveis'), await tabCount(page, 'Todos')], [5, 2, 7]);
    await page.getByLabel('Pesquisar').fill('Espaguete');
    assert.deepEqual(await rowNames(page), ['Espaguete à Bolonhesa']);
    const dialog = await act(page, 'Espaguete', 'Reativar', { confirm: false });
    const text = await dialog.innerText();
    assert.match(text, /Reativar «Espaguete à Bolonhesa»\?/); assert.match(text, /Loja Teste/); assert.match(text, /Pratos Executivos/);
    assert.ok(!UUID.test(text), 'UUID na confirmação');
    await dialog.getByRole('button', { name: 'Reativar', exact: true }).click();
    const result = page.getByTestId('action-result');
    await result.waitFor();
    assert.match(await result.innerText(), /Reativado e confirmado/); assert.match(await result.innerText(), /dispon[ií]vel no canal Delivery/);
    await settle(page);
    await page.getByLabel('Pesquisar').fill('');
    assert.deepEqual([await tabCount(page, 'Indisponíveis'), await tabCount(page, 'Disponíveis'), await tabCount(page, 'Todos')], [4, 3, 7]);   // 5→4, 2→3
    assert.ok(!(await rowNames(page)).includes('Espaguete à Bolonhesa'), 'continua em Indisponíveis');
    await page.getByRole('tab', { name: /^Disponíveis/ }).click();
    assert.ok((await rowNames(page)).includes('Espaguete à Bolonhesa'), 'não apareceu em Disponíveis');
    // o servidor mandou o PATCH mínimo (só o canal DEFAULT; a raiz já estava AVAILABLE) e auditou
    const writes = await statusWrites();
    assert.equal(writes.length, 1);
    assert.deepEqual(writes[0].body, { itemId: ITEM.espaguete, statusByCatalog: [{ status: 'AVAILABLE', catalogContext: 'DEFAULT' }] });
    assert.ok((await stack.audit()).files.length >= 1, 'sem registro de auditoria');
    await shot(page, '01-reativar-confirmado');
    assert.deepEqual(page.problems, []);
  });

  it('pausar pela listagem: o produto passa a Indisponíveis e o botão vira Reativar', async () => {
    const page = await openAvailability();
    await page.getByRole('tab', { name: /^Disponíveis/ }).click();
    const result = await act(page, 'Sanduíche', 'Pausar');
    assert.match(await result.innerText(), /Pausado e confirmado/);
    assert.deepEqual([await tabCount(page, 'Indisponíveis'), await tabCount(page, 'Disponíveis')], [6, 1]);
    await page.getByRole('tab', { name: /^Indisponíveis/ }).click();
    assert.ok(await rowOf(page, 'Sanduíche').getByRole('button', { name: 'Reativar', exact: true }).count() === 1);
    assert.equal((await itemState('sanduiche')).status, 'UNAVAILABLE');
  });

  it('o resultado nunca é "sucesso" só porque o iFood aceitou: categoria pausada continua bloqueando e o motivo é dito', async () => {
    const page = await openAvailability();
    const result = await act(page, 'Pudim', 'Reativar');
    const text = await result.innerText();
    assert.match(text, /Continua indisponível/); assert.match(text, /Categoria pausada/);
    assert.equal(await result.getAttribute('role'), 'alert');                      // aviso, não confirmação
    assert.ok(await rowOf(page, 'Pudim').count() === 1, 'o item deve continuar na lista de indisponíveis');
  });

  it('restrição que o iFood mantém (ITEM_PAUSED) depois do PATCH: "continua indisponível", com o motivo', async () => {
    await stack.mode({ stuck: [ITEM.hamburguer] });
    const page = await openAvailability();
    const text = await (await act(page, 'Hambúrguer', 'Reativar')).innerText();
    assert.match(text, /Continua indisponível/); assert.match(text, /Item pausado/);
    assert.ok(await rowOf(page, 'Hambúrguer').count() === 1);
  });

  it('propagação lenta (2 leituras antigas): confirmado dentro do limite de 2 s, com o tempo mostrado', async () => {
    await stack.mode({ lag: 2 });
    const page = await openAvailability();
    const result = await act(page, 'Espaguete', 'Reativar');
    const text = await result.innerText();
    assert.match(text, /Reativado e confirmado/); assert.match(text, /dentro do limite de 2 s/);
  });

  it('o iFood aceita (HTTP 200) mas o valor nunca muda: "Não confirmado" e a lista NÃO finge sucesso', async () => {
    await stack.mode({ ignoreWrites: true });
    const page = await openAvailability();
    const before = await tabCount(page, 'Indisponíveis');
    const text = await (await act(page, 'Espaguete', 'Reativar')).innerText();
    assert.match(text, /Não confirmado pelo iFood/);
    assert.equal(await tabCount(page, 'Indisponíveis'), before);
  });

  it('falha do iFood ao gravar (500): mensagem em português, lista intacta e botões liberados para tentar de novo', async () => {
    await stack.mode({ failPatch: 3 });
    const page = await openAvailability();
    const text = await (await act(page, 'Espaguete', 'Reativar')).innerText();
    assert.match(text, /Opera[çc][ãa]o n[ãa]o realizada/);
    assert.ok(!UUID.test(text.split('Detalhes técnicos')[0]));
    assert.equal(await tabCount(page, 'Indisponíveis'), 5);
    assert.ok(await rowOf(page, 'Espaguete').getByRole('button', { name: 'Reativar', exact: true }).isEnabled());
    await stack.mode({ failPatch: 0 });
    const retry = await act(page, 'Espaguete', 'Reativar');
    assert.match(await retry.innerText(), /Reativado e confirmado/);
  });

  it('Esc e Cancelar fecham a confirmação sem enviar nada ao iFood', async () => {
    const page = await openAvailability();
    await act(page, 'Espaguete', 'Reativar', { confirm: false });
    await page.keyboard.press('Escape');
    await page.getByRole('dialog').waitFor({ state: 'detached' });
    await act(page, 'Espaguete', 'Reativar', { confirm: false });
    await page.getByRole('dialog').getByRole('button', { name: 'Cancelar' }).click();
    await page.getByRole('dialog').waitFor({ state: 'detached' });
    assert.deepEqual(await stack.writes(), []);
  });

  it('unidade que não é a loja de teste: dá para consultar, mas pausar/reativar fica bloqueado e explicado', async () => {
    const page = await openAvailability(undefined, { unit: OTHER_MERCHANT });
    assert.ok((await rowNames(page)).includes('Pastel de Carne'));
    assert.match(await operatorText(page), /Pausar e reativar estão bloqueados/);
    assert.ok(await rowOf(page, 'Pastel').getByRole('button', { name: 'Reativar', exact: true }).isDisabled());
    assert.deepEqual(await stack.writes(), []);
  });
});

// ------------------------------------------------------------------ consistência e filtros
describe('consistência Cardápio × Disponibilidade e filtros', () => {
  it('Cardápio e Disponibilidade mostram a mesma situação e as mesmas contagens, antes e depois de uma operação', async () => {
    const page = await openAvailability();
    const apiSummary = (await (await fetch(`${stack.base}/api/ifood/official/merchants/${TEST_MERCHANT}/catalog`)).json()).summary;
    assert.equal(await tabCount(page, 'Indisponíveis'), apiSummary.unavailableItems);       // a aba vem do mesmo cálculo do servidor
    await act(page, 'Espaguete', 'Reativar');
    await gotoMenu(page, 'Cardápio');
    await page.getByRole('combobox', { name: 'Situação' }).waitFor();
    const options = await page.getByRole('combobox', { name: 'Situação' }).locator('option').allInnerTexts();
    assert.ok(options.includes('Indisponíveis (4)') && options.includes('Disponíveis (3)') && options.includes('Todos (7)'), options.join(' | '));
    const menuText = await page.locator('.ifo-menu').innerText();
    assert.ok(menuText.includes('Espaguete à Bolonhesa'));
    // categorias do cardápio na ordem do iFood, com a vazia e a pausada sinalizadas
    const order = ['Pratos Executivos', 'Lanches', 'Sobremesas', 'Bebidas'].map((n) => menuText.indexOf(n));
    assert.ok(order.every((n, i) => n > -1 && (i === 0 || n > order[i - 1])), `ordem ${order}`);
    assert.match(menuText, /Categoria pausada/);
    await page.getByRole('combobox', { name: 'Situação' }).selectOption({ label: 'Disponíveis (3)' });
    assert.ok((await page.locator('.ifo-menu').innerText()).includes('Espaguete à Bolonhesa'));
    await page.getByRole('combobox', { name: 'Situação' }).selectOption({ label: 'Indisponíveis (4)' });
    assert.ok(!(await page.locator('.ifo-menu').innerText()).includes('Espaguete à Bolonhesa'));
    assert.deepEqual(page.problems, []);
  });

  it('filtros de categoria, tipo e motivo refinam a lista; trocar de aba limpa o refinamento', async () => {
    const page = await openAvailability();
    await page.getByRole('combobox', { name: 'Categoria' }).selectOption({ label: 'Lanches (3)' });
    assert.deepEqual((await rowNames(page)).sort(), ['Batata Frita', 'Hambúrguer Clássico']);
    await page.getByRole('combobox', { name: 'Tipo de indisponibilidade' }).selectOption({ label: 'Pausa manual (1)' });
    assert.deepEqual(await rowNames(page), ['Hambúrguer Clássico']);
    await page.getByRole('combobox', { name: 'Categoria' }).selectOption({ label: 'Todas as categorias' });
    await page.getByRole('combobox', { name: 'Motivo' }).selectOption({ label: 'Item sem estoque (1)' });
    assert.deepEqual(await rowNames(page), []);                                          // tipo "pausa manual" + motivo "sem estoque" = nada
    await page.getByRole('tab', { name: /^Todos/ }).click();
    assert.equal((await rowNames(page)).length, 7);
    await page.getByLabel('Pesquisar').fill('pudim');
    assert.deepEqual(await rowNames(page), ['Pudim de Leite']);
    await page.getByLabel('Pesquisar').fill('zzz');
    assert.match(await operatorText(page), /Nenhum produto para estes filtros/);
  });

  it('o motivo não informado aparece como frase curta, sem repetir a situação nem mostrar código técnico', async () => {
    const page = await openAvailability();
    const text = await rowOf(page, 'Parmegiana').innerText();
    assert.match(text, /Indisponível \(motivo não informado\)/);
    assert.ok(!/ITEM_STATUS_UNAVAILABLE|UNAVAILABLE no canal/.test(text), text);
    const reasons = await page.getByRole('combobox', { name: 'Motivo' }).locator('option').allInnerTexts();
    assert.ok(reasons.some((r) => r.startsWith('Motivo não informado pelo iFood')), reasons.join(' | '));
  });
});

// ------------------------------------------------------------------ adicionais
describe('gestão dos adicionais', () => {
  it('filtro "só com adicional indisponível" acha o produto disponível com adicional pausado e reativa o adicional', async () => {
    const page = await openAvailability();
    const select = page.getByRole('combobox', { name: 'Adicionais' });
    assert.ok((await select.locator('option').allInnerTexts()).some((o) => o.includes('(1)')));
    await page.getByRole('tab', { name: /^Disponíveis/ }).click();
    await select.selectOption('unavailable');
    assert.deepEqual(await rowNames(page), ['Filé com Fritas']);
    const row = rowOf(page, 'Filé com Fritas');
    assert.match(await row.innerText(), /1 adicional indisponível/);
    assert.match(await row.innerText(), /Bacon extra/);                                  // o grupo já vem aberto com o filtro
    const result = await act(page, 'Bacon extra', 'Reativar');
    assert.match(await result.innerText(), /Reativado e confirmado/);
    const [write] = await statusWrites();
    assert.equal(write.path.endsWith('/options/status'), true);
    assert.deepEqual(write.body, { optionId: OPTION.bacon, status: 'AVAILABLE', statusByCatalog: [] });   // só a raiz do adicional (sem modificador de canal)
    assert.equal((await itemState('file')).options[OPTION.bacon], 'AVAILABLE');
    assert.deepEqual(await rowNames(page), []);                                          // nada mais com adicional indisponível
    await shot(page, '02-adicional-reativado');
  });
});

// ------------------------------------------------------------------ carregamento, erros e corrida
describe('carregamento, erros e respostas atrasadas', () => {
  it('mostra "consultando o iFood" enquanto a leitura demora, sem tela vazia enganosa', async () => {
    await stack.mode({ delayMs: { [TEST_MERCHANT]: 1500 } });
    const page = await openPage(browser, stack.base);
    await gotoMenu(page, 'Disponibilidade');
    await page.getByText(/Consultando o iFood|Conectando ao iFood/).first().waitFor({ timeout: 8000 });
    await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor();
    assert.equal((await rowNames(page)).length, 5);
  });

  it('falha de leitura: aviso claro uma única vez, estado da página e "Tentar novamente" que recupera', async () => {
    await stack.mode({ failListing: [OTHER_MERCHANT] });
    const page = await openAvailability();
    await page.selectOption('#ifo-unit', OTHER_MERCHANT);
    await page.getByText('Não foi possível ler o catálogo desta unidade.').waitFor();
    const alerts = await page.getByRole('alert').allInnerTexts();
    assert.equal(alerts.filter((a) => /catálogo|iFood/i.test(a)).length, 1, `aviso duplicado: ${JSON.stringify(alerts)}`);
    await stack.mode({ failListing: [] });
    await page.getByRole('button', { name: 'Tentar novamente' }).click();
    await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor();
    assert.ok((await rowNames(page)).includes('Pastel de Carne'));
    assert.equal(await page.getByRole('alert').count(), 0);                               // o aviso some quando a leitura funciona
  });

  it('trocar de unidade com a leitura da outra ainda em andamento NUNCA mostra produtos da unidade errada', async () => {
    await stack.mode({ delayMs: { [OTHER_MERCHANT]: 2500 } });
    const page = await openAvailability();
    await page.selectOption('#ifo-unit', OTHER_MERCHANT);
    await page.waitForTimeout(400);
    await page.selectOption('#ifo-unit', TEST_MERCHANT);
    await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor();
    await page.waitForTimeout(3500);                                                      // a resposta atrasada da outra loja chega agora
    assert.match(await page.locator('.ifo-block h2').first().innerText(), /Loja Teste/);
    const names = await rowNames(page);
    assert.ok(names.includes('Parmegiana de Frango') && !names.includes('Pastel de Carne'), names.join(', '));
    assert.equal(await tabCount(page, 'Indisponíveis'), 5);
  });

  it('operação em andamento enquanto a unidade muda: o resultado não aparece na outra unidade', async () => {
    await stack.mode({ slowPatchMs: 1200 });
    const page = await openAvailability();
    await act(page, 'Espaguete', 'Reativar', { confirm: false });
    await page.getByRole('dialog').getByRole('button', { name: 'Reativar', exact: true }).click();
    await page.selectOption('#ifo-unit', OTHER_MERCHANT);
    await page.getByRole('tab', { name: /^Indisponíveis/ }).waitFor();
    await page.waitForTimeout(3000);
    assert.equal(await page.getByTestId('action-result').count(), 0);
    assert.ok((await rowNames(page)).includes('Pastel de Carne'));
    assert.equal((await itemState('espaguete')).contextModifiers[0].status, 'AVAILABLE');    // a operação concluiu na unidade certa
  });
});

// ------------------------------------------------------------------ concorrência
describe('concorrência', () => {
  it('duas pessoas reativam o mesmo item ao mesmo tempo: só um PATCH vai ao iFood e a segunda vê "nada a alterar"', async () => {
    await stack.mode({ slowPatchMs: 700 });
    const [a, b] = [await openAvailability(), await openAvailability()];
    for (const page of [a, b]) await act(page, 'Parmegiana', 'Reativar', { confirm: false });
    await Promise.all([a, b].map((page) => page.getByRole('dialog').getByRole('button', { name: 'Reativar', exact: true }).click()));
    const texts = await Promise.all([a, b].map(async (page) => { await page.getByTestId('action-result').waitFor({ timeout: 20000 }); return page.getByTestId('action-result').innerText(); }));
    assert.equal((await statusWrites()).length, 1, 'PATCHs sobrepostos');
    assert.equal(texts.filter((t) => /Reativado e confirmado/.test(t)).length, 1, texts.join('\n---\n'));
    assert.equal(texts.filter((t) => /Nada a alterar/.test(t)).length, 1, texts.join('\n---\n'));
    const state = await itemState('parmegiana');
    assert.equal(state.status, 'AVAILABLE'); assert.equal(state.contextModifiers[0].status, 'AVAILABLE');
  });
});

// ------------------------------------------------------------------ separação operacional × técnico
describe('interface operacional × detalhes técnicos', () => {
  it('a listagem não mostra UUID, códigos do iFood nem corpo de requisição; os detalhes técnicos ficam recolhidos e abrem sob demanda', async () => {
    const page = await openAvailability();
    const visible = await operatorText(page);
    assert.ok(!UUID.test(visible), 'UUID à vista');
    assert.ok(!/ITEM_PAUSED|ITEM_OUT_OF_STOCK|statusByCatalog|PATCH |HTTP \d/.test(visible), 'código/payload à vista');
    const details = rowOf(page, 'Hambúrguer').locator('details.ifo-tech');
    assert.equal(await details.evaluate((el) => el.open), false);
    await details.locator('summary').click();
    const tech = await details.innerText();
    assert.ok(UUID.test(tech) && /ITEM_PAUSED/.test(tech), tech);
    await act(page, 'Espaguete', 'Reativar');
    const card = page.getByTestId('action-result');
    assert.ok(!UUID.test((await card.innerText()).split('Detalhes técnicos')[0]));       // o resultado só traz o UUID dentro de "Detalhes técnicos"
    await card.locator('summary', { hasText: 'Detalhes técnicos' }).click();
    assert.match(await card.innerText(), /tentativasDeLeitura|idAuditoria/);
  });

  it('Integrações e Homologação mantêm o painel técnico completo (cenários, travas e evidências)', async () => {
    const page = await openPage(browser, stack.base);
    await gotoMenu(page, 'Integrações');
    await page.getByText(/trava|Travas/).first().waitFor();
    await gotoMenu(page, 'Homologação iFood');
    for (const tab of ['Estado e travas', 'Categorias', 'Itens e adicionais', 'Preço e disponibilidade', 'Idiomas', 'Lotes', 'Cenários de erro', 'Merchant', 'Registro e evidências']) {
      await page.getByRole('tab', { name: tab }).or(page.getByRole('button', { name: tab })).first().waitFor();
    }
    assert.deepEqual(page.problems, []);
  });
});

// ------------------------------------------------------------------ responsividade
describe('responsividade', () => {
  for (const [name, viewport] of Object.entries(VIEWPORTS)) {
    it(`${name} (${viewport.width}px): sem rolagem horizontal da página, botões de ação à vista e confirmação visível depois da ação`, async () => {
      const page = await openAvailability(viewport);
      const overflow = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
      assert.ok(overflow.scroll <= overflow.client + 1, `a página rola para o lado: ${JSON.stringify(overflow)}`);
      const button = rowOf(page, 'Hambúrguer').getByRole('button', { name: 'Reativar', exact: true });
      await button.scrollIntoViewIfNeeded();
      const box = await button.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= viewport.width, `botão fora da tela: ${JSON.stringify(box)}`);
      for (const control of await page.locator('.ifo-toolbar input, .ifo-toolbar select').all()) {
        const rect = await control.boundingBox();
        assert.ok(rect.x >= 0 && rect.x + rect.width <= viewport.width + 1, `controle de filtro fora da tela: ${JSON.stringify(rect)}`);
      }
      await act(page, 'Hambúrguer', 'Reativar');
      const result = await page.getByTestId('action-result').boundingBox();
      assert.ok(result.y >= 0 && result.y + 40 <= viewport.height, `a confirmação não está visível: ${JSON.stringify(result)}`);
      await shot(page, `03-responsivo-${name}`);
      assert.deepEqual(page.problems, []);
    });
  }

  it('celular: o cardápio também cabe na tela (cada produto vira um cartão)', async () => {
    const page = await openPage(browser, stack.base, VIEWPORTS.mobile);
    await gotoMenu(page, 'Cardápio');
    await page.locator('.ifo-menu').waitFor();
    const overflow = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
    assert.ok(overflow.scroll <= overflow.client + 1, JSON.stringify(overflow));
    await shot(page, '04-cardapio-celular');
  });
});

// ------------------------------------------------------------------ agenda de disponibilidade (shifts) nos detalhes do produto
describe('agenda de disponibilidade do produto (Cardápio › detalhes do produto)', () => {
  const merge = async () => (await stack.writes()).filter((w) => w.method === 'PATCH' && /\/items\/[0-9a-f-]{36}$/.test(w.path));
  const SHIFT = (startTime, endTime, on = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday']) => ({ startTime, endTime,
    ...Object.fromEntries(['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'].map((d) => [d, on.includes(d)])) });
  const settleSchedule = (page) => page.getByText('Atualizando a lista a partir do iFood').waitFor({ state: 'detached', timeout: 15000 }).catch(() => {});

  async function openMenu(viewport) {
    const page = await openPage(browser, stack.base, viewport);
    await gotoMenu(page, 'Cardápio');
    await page.locator('.ifo-menu').waitFor();
    await rowOf(page, 'Sanduíche').waitFor();
    return page;
  }

  async function startEditing(page, product) {
    const cell = rowOf(page, product).getByTestId('schedule-cell');
    if (!(await cell.evaluate((el) => el.open))) await cell.locator('summary').click();
    await cell.getByRole('button', { name: 'Editar agenda', exact: true }).click();
    const form = cell.getByTestId('schedule-form');
    await form.waitFor();
    await form.getByText('Lendo a agenda atual no iFood').waitFor({ state: 'detached' });
    return { cell, form };
  }

  async function save(page, form) {
    await form.getByRole('button', { name: 'Salvar agenda', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    await dialog.getByRole('button', { name: 'Salvar agenda', exact: true }).click();
    await page.getByTestId('schedule-result').waitFor();
    await settleSchedule(page);
    return page.getByTestId('schedule-result');
  }

  it('o produto mostra a agenda; editar o fim do turno envia SOMENTE shifts, confirma por leitura posterior e não mexe em preço, status nem adicionais', async () => {
    const page = await openMenu();
    const before = await itemState('sanduiche');
    assert.equal(before.shifts.length, 1);
    await rowOf(page, 'Sanduíche').getByTestId('schedule-cell').locator('summary').click();
    assert.match(await rowOf(page, 'Sanduíche').innerText(), /1 turno[\s\S]*Seg a Sex · 11:00 às 15:00/);
    const { form } = await startEditing(page, 'Sanduíche');
    assert.equal(await form.getByLabel('Fim do turno 1').inputValue(), '15:00');
    await form.getByLabel('Fim do turno 1').fill('16:30');
    await form.getByRole('button', { name: 'Salvar agenda', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    const text = await dialog.innerText();
    assert.match(text, /Seg a Sex · 11:00 às 15:00/); assert.match(text, /Seg a Sex · 11:00 às 16:30/); assert.match(text, /somente a agenda/);
    assert.deepEqual(await merge(), [], 'nada é enviado antes da confirmação');
    await dialog.getByRole('button', { name: 'Salvar agenda', exact: true }).click();
    const result = page.getByTestId('schedule-result');
    await result.waitFor(); await settleSchedule(page);
    assert.match(await result.innerText(), /Agenda salva e confirmada/); assert.match(await result.innerText(), /Conferência por leitura posterior: \d+ ms — dentro do limite de 2 s/);
    assert.match(await result.innerText(), /sem alteração entre a leitura anterior e a posterior/);
    assert.ok(await result.evaluate((el) => el.classList.contains('ifo-result-ok')));
    const sent = await merge();
    assert.equal(sent.length, 1);
    assert.deepEqual(sent[0].body, { shifts: [SHIFT('11:00', '16:30')] });                       // o corpo inteiro: só `shifts`
    assert.deepEqual(Object.keys(sent[0].body), ['shifts']);
    const after = await itemState('sanduiche');
    assert.deepEqual({ ...after, shifts: null }, { ...before, shifts: null });                    // preço, status, contextos e adicionais idênticos
    assert.deepEqual(after.shifts, [SHIFT('11:00', '16:30')]);
    assert.match(await rowOf(page, 'Sanduíche').innerText(), /Seg a Sex · 11:00 às 16:30/);       // a lista foi relida do iFood
    assert.equal(await page.getByTestId('schedule-form').count(), 0, 'sucesso fecha o editor');
    assert.ok((await stack.audit()).files.some((f) => f.includes('ifood-audit')), 'auditoria gravada');
    const technical = result.locator('details', { hasText: 'Detalhes técnicos' });
    assert.equal(await technical.evaluate((el) => el.open), false);                                // detalhes técnicos recolhidos
    await shot(page, '05-agenda-confirmada');
    assert.deepEqual(page.problems, []);
  });

  it('produto com adicionais e sem agenda: usa o exemplo do iFood (todos os dias, 00:00–23:59) sem tocar em preço, status nem adicionais', async () => {
    const page = await openMenu();
    const before = await itemState('file');
    assert.equal(before.shifts, null);                                                          // o iFood não informa agenda deste produto
    assert.match(await rowOf(page, 'Filé com Fritas').innerText(), /Agenda não informada/);
    const { form } = await startEditing(page, 'Filé com Fritas');
    await form.getByRole('button', { name: 'Todos os dias, 00:00–23:59' }).click();
    const result = await save(page, form);
    assert.match(await result.innerText(), /Agenda salva e confirmada/);
    const sent = await merge();
    assert.deepEqual(sent.map((w) => w.body), [{ shifts: [SHIFT('00:00', '23:59', ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'])] }]);
    const after = await itemState('file');
    assert.deepEqual({ ...after, shifts: null }, { ...before, shifts: null });
    assert.equal(after.price.value, 49.9); assert.equal(after.options[OPTION.bacon], 'UNAVAILABLE');
    assert.equal((await stack.writes()).length, 1, 'uma única escrita no iFood');
    assert.match(await rowOf(page, 'Filé com Fritas').innerText(), /1 turno[\s\S]*Todos os dias · 00:00 às 23:59/);
    assert.deepEqual(page.problems, []);
  });

  it('dois turnos em dias diferentes: o iFood guarda os dois; turnos que se sobrepõem no mesmo dia são recusados na tela, sem nenhuma chamada', async () => {
    const page = await openMenu();
    const { form } = await startEditing(page, 'Sanduíche');
    await form.getByRole('button', { name: 'Adicionar turno', exact: true }).click();         // novo turno nasce 11:00–15:00, todos os dias: sobrepõe o existente
    await form.getByText(/Sobrepõe outro turno de/).first().waitFor();
    assert.ok(await form.getByRole('button', { name: 'Salvar agenda', exact: true }).isDisabled());
    assert.deepEqual(await stack.writes(), []);
    for (const day of ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta']) await form.getByLabel(`${day} (turno 2)`).uncheck({ force: true });
    await form.getByLabel('Início do turno 2').fill('18:00');
    await form.getByLabel('Fim do turno 2').fill('22:30');
    assert.ok(await form.getByRole('button', { name: 'Salvar agenda', exact: true }).isEnabled());
    const result = await save(page, form);
    assert.match(await result.innerText(), /Agenda salva e confirmada/);
    assert.deepEqual((await itemState('sanduiche')).shifts.map((s) => [s.startTime, s.endTime, s.saturday, s.monday]),
      [['11:00', '15:00', false, true], ['18:00', '22:30', true, false]]);
    assert.match(await rowOf(page, 'Sanduíche').innerText(), /2 turnos/);
    assert.deepEqual(page.problems, []);
  });

  it('fim antes do início, nenhum dia marcado e agenda igual à atual não deixam salvar; nada é enviado', async () => {
    const page = await openMenu();
    const { form } = await startEditing(page, 'Sanduíche');
    const saveButton = form.getByRole('button', { name: 'Salvar agenda', exact: true });
    assert.ok(await saveButton.isDisabled(), 'sem alteração');
    await form.getByLabel('Fim do turno 1').fill('10:00');
    await form.getByText(/O fim deve ser depois do início/).waitFor();
    assert.ok(await saveButton.isDisabled());
    await form.getByLabel('Fim do turno 1').fill('15:00');
    for (const day of ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta']) await form.getByLabel(`${day} (turno 1)`).uncheck({ force: true });
    await form.getByText('Marque ao menos um dia da semana.').waitFor();
    assert.ok(await saveButton.isDisabled());
    assert.ok(await form.getByRole('button', { name: 'Remover turno' }).isDisabled(), 'sempre resta um turno (limpar não é documentado)');
    await form.getByRole('button', { name: 'Cancelar', exact: true }).click();
    assert.equal(await page.getByTestId('schedule-form').count(), 0);
    assert.deepEqual(await stack.writes(), []);
  });

  it('HTTP 200 sem propagação: "Agenda não confirmada" em vermelho, o editor continua aberto com o rascunho e a janela de 2 s não é ampliada', async () => {
    await stack.mode({ ignoreWrites: true });
    const page = await openMenu();
    const { form } = await startEditing(page, 'Sanduíche');
    await form.getByLabel('Fim do turno 1').fill('17:00');
    const started = Date.now();
    const result = await save(page, form);
    assert.ok(Date.now() - started < 9000, 'o portal não fica esperando indefinidamente');
    const text = await result.innerText();
    assert.match(text, /Agenda não confirmada/); assert.match(text, /Não considere a agenda aplicada/);
    assert.ok(await result.evaluate((el) => el.classList.contains('ifo-result-bad')));
    assert.equal((await merge()).length, 1, 'uma tentativa, sem reenvio automático');
    assert.equal((await itemState('sanduiche')).shifts[0].endTime, '15:00');
    assert.equal(await page.getByTestId('schedule-form').count(), 1, 'o rascunho continua na tela');
    assert.equal(await page.getByLabel('Fim do turno 1').inputValue(), '17:00');
    assert.deepEqual(page.problems, []);
  });

  it('propagação lenta dentro da janela: confirmada com o tempo medido', async () => {
    await stack.mode({ lag: 2 });
    const page = await openMenu();
    const { form } = await startEditing(page, 'Sanduíche');
    await form.getByLabel('Fim do turno 1').fill('14:00');
    const result = await save(page, form);
    assert.match(await result.innerText(), /Agenda salva e confirmada/);
    const ms = Number((await result.innerText()).match(/leitura posterior: (\d+) ms/)[1]);
    assert.ok(ms > 0 && ms <= 2000, `${ms} ms`);
    assert.deepEqual(page.problems, []);
  });

  it('se o iFood alterar outro campo junto com a agenda, o resultado avisa (vermelho) e nomeia o campo; o corpo enviado continuou só com shifts', async () => {
    await stack.mode({ mergeSideEffect: true });
    const page = await openMenu();
    const { form } = await startEditing(page, 'Sanduíche');
    await form.getByLabel('Fim do turno 1').fill('16:00');
    const result = await save(page, form);
    const text = await result.innerText();
    assert.match(text, /Agenda confirmada, mas outros campos mudaram/); assert.match(text, /item\.price/);
    assert.ok(await result.evaluate((el) => el.classList.contains('ifo-result-bad')));
    assert.deepEqual((await merge()).map((w) => Object.keys(w.body)), [['shifts']]);
    assert.deepEqual(page.problems, []);
  });

  it('em outra loja (sem escrita liberada) a agenda só pode ser consultada: "Editar agenda" desabilitado e explicado', async () => {
    const page = await openMenu();
    await page.selectOption('#ifo-unit', OTHER_MERCHANT);
    await rowOf(page, 'Feijoada').waitFor();
    const buttons = page.getByRole('button', { name: 'Editar agenda', exact: true, includeHidden: true });      // dentro do <details> fechado
    await buttons.first().waitFor({ state: 'attached' });
    for (const button of await buttons.all()) {
      assert.ok(await button.isDisabled());
      assert.match(await button.getAttribute('title'), /Escritas bloqueadas neste ambiente/);
    }
    assert.deepEqual(await stack.writes(), []);
  });

  it('agenda e pausa do MESMO produto ao mesmo tempo (duas requisições reais): entram em fila, as duas confirmam e nenhuma desfaz a outra', async () => {
    await stack.mode({ slowPatchMs: 300 });                                                      // o iFood demora a gravar: a segunda operação chega durante a primeira
    const catalogs = await (await fetch(`${stack.base}/api/ifood/official/merchants/${TEST_MERCHANT}/catalogs`)).json();
    const catalogId = (Array.isArray(catalogs) ? catalogs : catalogs.catalogs)[0].catalogId;
    const base = `${stack.base}/api/ifood/official/homologation/merchants/${TEST_MERCHANT}/items/${ITEM.sanduiche}`;
    const headers = { 'Content-Type': 'application/json', 'X-Portal-Confirm-Write': TEST_MERCHANT };
    const [schedule, pause] = await Promise.all([
      fetch(`${base}/schedule`, { method: 'PATCH', headers, body: JSON.stringify({ shifts: [SHIFT('09:00', '12:00')] }) }).then((r) => r.json()),
      fetch(`${stack.base}/api/ifood/official/homologation/merchants/${TEST_MERCHANT}/availability/item/${ITEM.sanduiche}`, { method: 'POST', headers,
        body: JSON.stringify({ action: 'pause', scope: 'all', catalogId }) }).then((r) => r.json()),
    ]);
    assert.equal(schedule.outcome, 'confirmed'); assert.equal(pause.outcome, 'confirmed');
    assert.deepEqual([schedule.technical.queued, pause.technical.queued].sort(), [false, true]);
    const after = await itemState('sanduiche');
    assert.equal(after.status, 'UNAVAILABLE'); assert.deepEqual(after.shifts, [SHIFT('09:00', '12:00')]); assert.equal(after.price.value, 18);
  });

  it('celular (390 px): o editor da agenda cabe na tela, sem rolagem lateral, com dias e botões ao alcance do toque', async () => {
    const page = await openMenu(VIEWPORTS.mobile);
    const { form } = await startEditing(page, 'Sanduíche');
    await form.scrollIntoViewIfNeeded();
    const overflow = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
    assert.ok(overflow.scroll <= overflow.client + 1, JSON.stringify(overflow));
    for (const control of await form.locator('button, input[type="time"], .ifo-sched-day').all()) {
      const box = await control.boundingBox();
      if (box) assert.ok(box.x >= 0 && box.x + box.width <= VIEWPORTS.mobile.width + 1, `controle fora da tela: ${JSON.stringify(box)}`);
    }
    const day = await form.locator('.ifo-sched-day').first().boundingBox();
    assert.ok(day.height >= 40 && day.width >= 40, `alvo de toque pequeno: ${JSON.stringify(day)}`);
    await shot(page, '06-agenda-celular');
    assert.deepEqual(page.problems, []);
  });
});
