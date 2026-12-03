# Testes de navegador (e2e) — Gestão iFood

Abrem o portal num Chromium de verdade e exercitam a interface **contra o backend real** (roteadores `/api/ifood/official/*`, travas de
escrita, conferência por leitura posterior de 2 s, auditoria) com um **iFood simulado em memória**. Não chamam o iFood, não usam banco,
Blob, produção, login nem a `main`. Qualquer tentativa de usar a rede real derruba o teste (`fake_portal.py` bloqueia o transporte HTTP).

## Como rodar

```
npm install                           # dependências do projeto
npm install --no-save playwright-core # só para rodar o e2e; não altera package.json
npm run test:e2e
```

O teste usa, nesta ordem: `E2E_CHROME` (caminho de um Chrome/Chromium/Edge), `@sparticuz/chromium` (se instalado) ou o Chrome/Edge
instalados no computador. No Windows o Edge já vem instalado, então normalmente nada mais é preciso.

| Variável | Para quê |
|---|---|
| `E2E_CHROME` | caminho do navegador (opcional) |
| `E2E_PYTHON` | Python do backend (padrão `python`/`python3`; precisa de `fastapi`, `uvicorn`, `httpx` do `requirements.txt`) |
| `E2E_DIST` | pasta de um build já pronto do frontend (padrão: gera um `vite build` numa pasta temporária; `dist/` não é tocado) |
| `E2E_TOOLS` | pasta extra onde procurar `playwright-core` / `@sparticuz/chromium` |
| `E2E_SHOTS` | pasta das capturas de tela (padrão `tests/e2e/artifacts/`, ignorada pelo git) |

## O que cobrem (`ifood-portal.e2e.mjs`)

- navegação: menu agrupado, as cinco páginas da Gestão iFood, unidade compartilhada, páginas de monitoramento preservadas;
- fluxo selecionar unidade → localizar → pausar/reativar → confirmar → números e listas atualizados (com o PATCH exato enviado e auditoria);
- resultado honesto: categoria pausada, restrição que o iFood mantém, HTTP 200 sem propagação, propagação lenta, falha 500;
- Cardápio × Disponibilidade, filtros (categoria, tipo, motivo, adicionais), motivo não informado;
- adicionais (filtro e reativação), carregamento/erros, **corrida entre unidades**, operação em andamento ao trocar de unidade;
- **concorrência** (duas pessoas no mesmo item → um único PATCH);
- separação operacional × técnica (sem UUID/código/payload à vista);
- responsividade em 1366 / 820 / 390 px (sem rolagem lateral, botão à vista, confirmação visível).

## O iFood simulado (`fake_portal.py`)

Duas lojas: a loja de teste (a única que aceita escrita) e uma segunda, só leitura. A loja de teste tem 7 produtos em 4 categorias (uma
pausada, uma vazia), pausas manuais, sem estoque, "motivo não informado", raiz disponível com canal pausado e um adicional pausado.
As rotas `/__e2e/*` só existem aqui: `reset`, `mode` (atraso, propagação lenta, falhas, restrição "presa", `ignoreWrites`), `writes`, `state`.

## O que estes testes **não** provam

Que o iFood real se comporte como o simulado (por isso a homologação real e o roteiro manual existem), 401/429 reais, 100+ itens em lote,
agenda de disponibilidade (`shifts`) e o login. Veja `ROTEIRO_TESTES_MANUAIS_HOMOLOGACAO.md`.
