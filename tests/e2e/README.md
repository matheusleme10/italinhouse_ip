# Testes de navegador (e2e) — Gestão iFood

Abrem o portal num Chromium de verdade e exercitam a interface **contra o backend real** (roteadores `/api/ifood/official/*`, travas de
escrita, conferência por leitura posterior de 2 s, auditoria) com um **iFood simulado em memória**. Não chamam o iFood, não usam banco,
Blob, produção, login nem a `main`. Qualquer tentativa de usar a rede real derruba o teste (`fake_portal.py` bloqueia o transporte HTTP).

## Como rodar

```
npm ci            # instala EXATAMENTE o que está em package-lock.json (inclui playwright-core 1.65.2)
npm run test:e2e
```

`playwright-core` é uma `devDependency` com **versão exata** (`1.65.2`) em `package.json` e `package-lock.json`: não há mais
`npm install --no-save`. Ele é só a biblioteca de controle do navegador (não baixa nenhum navegador nem roda scripts de instalação),
então não pesa na publicação da Vercel. O navegador em si vem do computador: o teste usa, nesta ordem, `E2E_CHROME` (caminho de um
Chrome/Chromium/Edge), `@sparticuz/chromium` (opcional, só se estiver instalado — útil em Linux/CI sem Chrome; exige Node 22.17+ e
**não** faz parte do projeto) ou o Chrome/Edge instalados. No Windows o Edge já vem instalado, então nada mais é preciso.

Para atualizar a versão: `npm install --save-dev --save-exact playwright-core@<versão>` e commitar `package.json` + `package-lock.json`
juntos (a `main` e a Vercel continuam sem usar o pacote; ele só entra no `npm ci` de desenvolvimento).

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
- **concorrência** (duas pessoas no mesmo item → um único PATCH; agenda e pausa do mesmo produto entram em fila);
- **agenda de disponibilidade** (`shifts`) nos detalhes do produto: edição, confirmação, PATCH com SOMENTE `shifts`, leitura posterior, validações,
  não confirmada, campo alterado fora da agenda, loja sem escrita liberada, celular;
- separação operacional × técnica (sem UUID/código/payload à vista);
- responsividade em 1366 / 820 / 390 px (sem rolagem lateral, botão à vista, confirmação visível).

## O iFood simulado (`fake_portal.py`)

Duas lojas: a loja de teste (a única que aceita escrita) e uma segunda, só leitura. A loja de teste tem 7 produtos em 4 categorias (uma
pausada, uma vazia), pausas manuais, sem estoque, "motivo não informado", raiz disponível com canal pausado e um adicional pausado.
O "Sanduíche Natural" já tem uma agenda (Seg–Sex, 11:00–15:00); os demais não informam agenda. O `PATCH /items/{id}` simulado é um JSON Merge Patch
(só os campos enviados mudam; lista substituída; 400 se um turno vier incompleto).
As rotas `/__e2e/*` só existem aqui: `reset`, `mode` (atraso, propagação lenta, falhas, restrição "presa", `ignoreWrites`, `mergeSideEffect`), `writes`, `state`.

## O que estes testes **não** provam

Que o iFood real se comporte como o simulado (por isso a homologação real e o roteiro manual existem), 401/429 reais, 100+ itens em lote,
como o iFood real trata a agenda (formato de horário além de `HH:mm`, virada de meia-noite, limpar a agenda, datas especiais — veja
`HOMOLOGACAO_IFOOD.md` §9) e o login. Veja `ROTEIRO_TESTES_MANUAIS_HOMOLOGACAO.md`.
