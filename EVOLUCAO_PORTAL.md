# Evolução do Portal de Itens Pausados — diagnóstico, navegação, temas e configuração

Branch `dev/login-individual-ifood-oficial`. Nada aqui altera o PostgreSQL, a `main`, a produção ou o login (o login individual segue desativado pela sua feature flag). Os indicadores históricos, as fórmulas e as páginas de monitoramento não foram tocados. Planejamento de perfis: `PLANEJAMENTO_PERFIS_ACESSO.md`. Homologação iFood: `HOMOLOGACAO_IFOOD.md`.

## 0. Diagnóstico inicial (antes das alterações)

O `App.jsx` controla a navegação por estado (`tab`), com um menu lateral plano (`ADMIN_TABS`/`FRANCHISE_TABS`) e páginas carregadas sob demanda. Dados de monitoramento vêm do PostgreSQL (coleta → GitHub Actions → armazenamento privado → dashboard); a API oficial do iFood só era usada na aba "API iFood".

| Aba (id) | Página | Observação do diagnóstico |
|---|---|---|
| Geral da Rede (`network`) | NetworkPage | Dashboard do administrador (indicadores atuais) |
| Franquias (`franch`) | FranchPage | Comparativo por franquia |
| Itens (`items`) | ItemsOverviewPage / FranchiseCatalogPage | Itens pausados; dias pausados e ativos |
| Categorias (`cats`) | CatPage | Disponibilidade/indisponibilidade por categoria |
| Ranking (`rank`) | RankPage | Ranking das unidades |
| Forneria (`forneria`) | ForneriaPage | Dados próprios da Forneria |
| Potencial (`revenue`) | PotentialPageV2 | Regras de cálculo próprias |
| Central de Alertas (`alerts`) | AlertsPage / FranchiseAlertsPage | Alertas e regras de ocultação |
| Gestão (`access`) | ManagementPage | E-mails com acesso e logs de acesso |
| Avisos (`notify`) | AutomatedNotificationPage | Avisos automáticos |
| Atualizar Dados (`update`) | AdminPage | Carga/sincronização atuais |
| API iFood (`ifood`) | IFoodOfficialPage | **Tela única** com conexão, catálogo, disponibilidade, homologação e forms; UUIDs e JSON à vista; reativar só pelo formulário (UUID + payload) |

Problemas encontrados na área iFood: (1) a reativação pelo formulário enviava só o status da raiz e deixava o modificador do canal DEFAULT indisponível, mas o resultado aparecia como "confirmado"; (2) restrições (categoria pausada, `unsellableItems`) nunca eram informadas; (3) tudo concentrado em uma tela, com detalhes técnicos misturados à operação. Correções: `HOMOLOGACAO_IFOOD.md` seção 5-B e seção 3.

## 1. Menu lateral agrupado (administrador)

Só reorganiza a navegação: cada aba mantém o mesmo `id`, a mesma rota e a mesma página. Definição em `src/utils/nav-groups.js`; os rótulos em `src/constants.js`.

| Grupo | Itens |
|---|---|
| Visão geral | Dashboard (antes "Geral da Rede") |
| Monitoramento | Categorias · Itens Pausados · Ranking · Potencial · Central de Alertas · Avisos · Franquias · Forneria |
| Gestão iFood (API) | Cardápio · Disponibilidade · Gestão da Loja |
| Administração | Atualizar Dados · Logs de Acesso e Auditoria · Usuários e Acessos (quando o login individual estiver ativo) · Integrações · Homologação iFood |

- **Categorias** e **Itens Pausados** continuam páginas separadas, com os indicadores de disponibilidade por categoria e de dias pausados/ativos exatamente como estavam.
- **Atualizar Dados** continua disponível aos administradores enquanto a coleta atual for necessária.
- "Logs de Acesso e Auditoria" é a antiga aba "Gestão" (e-mails com acesso e logs de acesso). **Franquias** e **Avisos** não estavam na estrutura proposta; ficaram em Monitoramento para não sumirem.
- Uma aba que não esteja em nenhum grupo cai em "Outros": nada desaparece em silêncio (há teste para isso).
- Franqueados continuam com a lista simples atual (sem grupos).
- Em telas estreitas os títulos dos grupos são ocultados e o menu mantém o comportamento compacto existente.

## 2. Forneria desativável por configuração

A Forneria foi preservada integralmente (página, dados, cálculos). Passa a existir uma chave de funcionalidade em `src/config/features.js`:

```
VITE_FEATURE_FORNERIA=false    # oculta o item de menu e a rota da Forneria
```

- Padrão: **ligada** (sem a variável, nada muda).
- Desligar **não exclui nada**: a coleta e o processamento dos dados da Forneria continuam; só a entrada de menu e a rota saem. Religar = remover a variável (ou `true`) e publicar de novo.
- É uma variável de **build** (Vite): vale para Vercel e para o build de AWS, sem depender de código específico de hospedagem. Mudar exige novo build/deploy. Se no futuro for preciso ligar/desligar sem deploy, a evolução natural é servir a chave por um endpoint de configuração do backend (ainda não implementado).
- Valores reconhecidos como desligado: `false`, `0`, `off`, `no`, `não`, `desligado`. Valor irreconhecível **não** desliga nada.

## 3. Temas por marca (estrutura centralizada)

Fonte única: `src/config/brand-themes.js`. Cada marca define nome, descrição, cor, tom suave (`soft`), tom forte e contraste (derivados da cor), regras de reconhecimento e a marca gráfica (`mark`). `src/utils/brands.js` passa a ler dessa configuração (`BRANDS`, `brandById` e `identifyBrand` mantêm o mesmo contrato e os mesmos valores de antes: Ital in House vermelho `#C8102E`, Fast Food Caipira laranja `#E76F19`, City Burger azul `#1769E0`, Green verde `#16845B`).

Como o tema chega à tela, sem condicionais de cor espalhadas:

1. `getBrandTheme(id)` devolve o tema; `brandThemeVars(tema)` gera as variáveis CSS `--portal-accent`, `--portal-accent-soft`, `--portal-accent-strong`, `--portal-accent-contrast` (e `--brand-mark-from/to`).
2. O `App` aplica essas variáveis no contêiner do portal (`style={brandThemeVars(activeBrand)}`); o CSS existente já consome `--portal-accent*`.
3. O `PortalHeader` recebe o tema e mostra **nome da marca + unidade** e a **marca gráfica** (`BrandMark`): logo oficial quando `mark.logo` estiver preenchido; senão um monograma na cor da marca (Ital mantém o monograma "IH" atual).

**Hoje o tema é aplicado** quando um franqueado escolhe marca e unidade (comportamento que já existia para a cor de destaque, agora centralizado e completo com nome/logo/unidade). O administrador sem marca selecionada continua com a identidade atual do portal (nenhuma mudança visual).

**Para adicionar uma marca ou um logo oficial**: incluir/editar uma entrada em `BRAND_THEMES` e, se houver arquivo, publicá-lo em `public/brands/<id>.png|svg` e preencher `mark.logo`. Nenhum componente muda.

Limitações e pendências desta estrutura:

- O repositório só contém a identidade do Ital in House; **não há logos oficiais de Fast Food Caipira, City Burger e Green**. Enquanto isso usam monograma na cor oficial (FC, CB, G). Precisamos dos arquivos para finalizar.
- Ainda **não** aplicamos o tema (a) ao administrador quando filtra uma marca e (b) às páginas iFood pela marca da unidade selecionada (`identifyBrand` do nome da loja). A estrutura permite: basta passar o tema escolhido a `brandThemeVars`. Fica para a etapa de perfis.
- Os gráficos e os componentes com cores fixas (`C.red` etc.) não foram migrados; só o destaque do menu, botões primários e a marca. Migrar o restante é incremental e opcional.

## 4. O que foi preservado

Dashboard e indicadores · Categorias (disponibilidade/indisponibilidade por categoria) · Itens Pausados (dias pausados e ativos) · Ranking · Potencial e suas regras · Central de Alertas e Avisos · filtros por marca, unidade e período · histórico · atualização/sincronização · Forneria · login antigo e login individual (flag desligada) · travas de segurança, auditoria e isolamento do armazenamento do iFood.

## 5. Testes

`tests/js/nav-themes.test.mjs` (8): grupos e ordem, nada some do menu, franqueado sem grupos, chave da Forneria (padrão, valores, só esconde), cores/textos das marcas idênticos aos de antes, variáveis do tema, contexto do menu e renderização do `PortalHeader`.
