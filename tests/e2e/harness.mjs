// Infraestrutura dos testes de navegador: sobe o servidor simulado (tests/e2e/fake_portal.py), abre o Chromium e oferece ajudantes.
// Nada aqui toca o iFood real, o banco, o Blob, a produção ou o login: o iFood é um mini-iFood em memória.
//
// Variáveis opcionais:
//   E2E_PYTHON  executável do Python (padrão: python no Windows, python3 nos demais)
//   E2E_DIST    pasta do build do frontend (padrão: gera um build novo em uma pasta temporária, sem tocar em dist/)
//   E2E_CHROME  caminho de um Chrome/Chromium/Edge (padrão: @sparticuz/chromium se existir; senão Chrome ou Edge instalados)
//   E2E_TOOLS   pasta extra onde procurar @sparticuz/chromium (e playwright-core, se não estiver em node_modules). `playwright-core` NÃO é
//               instalado à mão: está fixado (versão exata) em devDependencies e no package-lock.json — `npm ci` o instala.
//   E2E_SHOTS   pasta das capturas de tela/evidências (padrão: tests/e2e/artifacts, ignorada pelo git)
import { spawn, spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { mkdirSync, existsSync } from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(here, '..', '..');
export const SHOTS = process.env.E2E_SHOTS || path.join(here, 'artifacts');
mkdirSync(SHOTS, { recursive: true });

const requireFrom = createRequire(import.meta.url);
const searchPaths = [ROOT, process.env.E2E_TOOLS].filter(Boolean);
function tryRequire(name) {
  try { return requireFrom(requireFrom.resolve(name, { paths: searchPaths })); } catch { return null; }
}

export const TEST_MERCHANT = '6f2f3b1e-8f3a-4b6e-9d0a-1c2d3e4f5a6b';
export const OTHER_MERCHANT = '11111111-2222-4333-8444-555555555555';
export const ITEM = {
  parmegiana: 'aaaaaaaa-0000-4000-8000-000000000001', espaguete: 'aaaaaaaa-0000-4000-8000-000000000002', file: 'aaaaaaaa-0000-4000-8000-000000000003',
  hamburguer: 'aaaaaaaa-0000-4000-8000-000000000004', sanduiche: 'aaaaaaaa-0000-4000-8000-000000000005', batata: 'aaaaaaaa-0000-4000-8000-000000000006',
  pudim: 'aaaaaaaa-0000-4000-8000-000000000007',
};
export const OPTION = { bacon: 'cccccccc-0000-4000-8000-000000000001', queijo: 'cccccccc-0000-4000-8000-000000000002' };

const freePort = () => new Promise((resolve, reject) => {
  const server = net.createServer();
  server.listen(0, '127.0.0.1', () => { const { port } = server.address(); server.close(() => resolve(port)); });
  server.on('error', reject);
});

function buildFrontend() {
  if (process.env.E2E_DIST) return process.env.E2E_DIST;
  const out = path.join(os.tmpdir(), 'portal-e2e-dist');
  const vite = path.join(ROOT, 'node_modules', 'vite', 'bin', 'vite.js');
  const result = spawnSync(process.execPath, [vite, 'build', '--outDir', out, '--emptyOutDir'], { cwd: ROOT, encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`vite build falhou:\n${result.stdout}\n${result.stderr}`);
  return out;
}

export async function startStack() {
  const dist = buildFrontend();
  const port = await freePort();
  const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const child = spawn(python, ['-m', 'uvicorn', 'fake_portal:app', '--app-dir', path.join(ROOT, 'tests', 'e2e'), '--host', '127.0.0.1', '--port', String(port), '--log-level', 'warning'],
    { cwd: ROOT, env: { ...process.env, E2E_DIST: dist, PYTHONIOENCODING: 'utf-8' }, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  child.stdout.on('data', (d) => { log += d; });
  child.stderr.on('data', (d) => { log += d; });
  const base = `http://127.0.0.1:${port}`;
  const started = Date.now();
  for (;;) {
    if (child.exitCode !== null) throw new Error(`o servidor simulado terminou:\n${log}`);
    try { const r = await fetch(`${base}/api/session`); if (r.ok) break; } catch { /* ainda subindo */ }
    if (Date.now() - started > 40000) { child.kill(); throw new Error(`o servidor simulado não subiu em 40 s:\n${log}`); }
    await new Promise((r) => setTimeout(r, 250));
  }
  const call = async (method, route, body) => {
    const response = await fetch(`${base}${route}`, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
    return response.json();
  };
  return {
    base, log: () => log,
    reset: () => call('POST', '/__e2e/reset'),
    mode: (patch) => call('POST', '/__e2e/mode', patch),
    writes: () => call('GET', '/__e2e/writes'),
    state: () => call('GET', '/__e2e/state'),
    listings: () => call('GET', '/__e2e/listings'),
    audit: () => call('GET', '/__e2e/audit'),
    stop: () => new Promise((resolve) => { child.once('exit', resolve); child.kill(); setTimeout(resolve, 3000); }),
  };
}

export async function launchBrowser() {
  const core = tryRequire('playwright-core');
  if (!core) throw new Error('playwright-core não encontrado. Ele é uma devDependency fixada em package.json/package-lock.json: rode `npm ci` (ou `npm install`) na raiz do projeto. Sem Chrome/Edge instalado, defina E2E_CHROME ou E2E_TOOLS (veja tests/e2e/README.md).');
  const { chromium } = core;
  if (process.env.E2E_CHROME) return chromium.launch({ executablePath: process.env.E2E_CHROME, headless: true });
  const sparticuz = tryRequire('@sparticuz/chromium');
  if (sparticuz) {
    const mod = sparticuz.default || sparticuz;
    return chromium.launch({ executablePath: await mod.executablePath(), args: mod.args, headless: true });
  }
  for (const channel of ['chrome', 'msedge']) {
    try { return await chromium.launch({ channel, headless: true }); } catch { /* tenta o próximo */ }
  }
  throw new Error('Nenhum navegador encontrado. Defina E2E_CHROME ou instale Chrome/Edge.');
}

export const VIEWPORTS = { desktop: { width: 1366, height: 820 }, tablet: { width: 820, height: 1000 }, mobile: { width: 390, height: 800 } };

const openedContexts = [];
export async function closeOpened() {
  while (openedContexts.length) await openedContexts.pop().close().catch(() => {});
}

export async function openPage(browser, base, viewport = VIEWPORTS.desktop) {
  const context = await browser.newContext({ viewport, locale: 'pt-BR' });
  openedContexts.push(context);
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const problems = [];
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  page.on('console', (message) => { if (message.type() === 'error' && !/favicon|Failed to load resource/.test(message.text())) problems.push(`console: ${message.text()}`); });
  page.problems = problems;
  await page.goto(base, { waitUntil: 'domcontentloaded' });
  return page;
}

// Abre uma página da Gestão iFood pelo menu lateral (como o administrador faz).
export async function gotoMenu(page, label) {
  const entry = page.getByRole('button', { name: label, exact: true }).or(page.getByRole('tab', { name: label, exact: true })).first();
  await entry.waitFor({ state: 'visible', timeout: 20000 });
  await entry.click();
}

export const shot = (page, name) => page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false });
export const exists = (file) => existsSync(file);
