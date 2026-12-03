# Evolução Visual e UX — Portal de Gestão Operacional Ital'in House

Branch: `dev/redesign-ux-portal` (criada a partir de `dev/login-individual-ifood-oficial`).

> Nenhuma regra de negócio, fórmula histórica, endpoint, contrato da API do iFood, banco PostgreSQL, migração, mecanismo de autenticação, trava de segurança ou isolamento entre Preview e Produção foi alterado.

## 1. Diagnóstico inicial

- **CSS legado fragmentado:** `src/styles/theme.css` acumulava ~115 KB com múltiplas camadas minificadas sobrepostas (redesigns anteriores empilhados + 5 rodadas de correções para modo escuro) e cores fixas (`#fff`, `#C8102E`, `#E11D48`) espalhadas em estilos inline.
- **Ruído visual e densidade irregular:** fundos com gradientes radiais e grade fixa em `body::before`, sombras excessivas, títulos muito altos em páginas operacionais e micro-tipografia (`7.5px–9.5px`) de baixa legibilidade.
- **Inconsistências no modo escuro e contraste:** selects/botões de `AlertsPage`, `AlertIgnoreForm`, `AlertIgnoreManager` e abas de `FranchPage` usavam fundo branco fixo; o cartão de confirmação de agenda (`ScheduleResultCard`) exibia turnos em vermelho escuro sobre fundo verde de sucesso; `CatPage` concatenava `'1A'` em variável CSS (`scColor + '1A'`).
- **Navegação e responsividade:** sidebar desktop sem opção de recolher; menu móvel (`<= 720px`) comprimia logo, links truncados (`Disponibili...`) e ações em uma única faixa; barra de filtros da `Disponibilidade` quebrava em duas linhas irregulares.

## 2. Design System centralizado

Arquitetura CSS modular e orientada a tokens (compatível com modo claro e escuro por construção):

| Arquivo | Responsabilidade |
|---|---|
| `src/styles/tokens.css` | Tokens centrais: superfícies, bordas hairline, hierarquia tipográfica (Inter + `tabular-nums`), escala de espaçamento (4px), raios, sombras sutis, cores semânticas fixas e mapeamento das variáveis `--ih-*` consumidas por `src/constants.js`. |
| `src/styles/components.css` | Primitivos reutilizáveis: `.ui-page-header`, `.ui-btn*`, `.ui-input`, `.ui-select`, `.ui-segmented`, `.ui-bar-track`, `.ui-alert*`, `.ui-empty`, `.ui-skeleton*`, `.surface-card`, `.kpi-card`, `.ui-pill`. |
| `src/styles/theme.css` | Layout da aplicação, sidebar recolhível, navegação móvel em duas linhas, filtros globais, calendário, barra de marcas, login, seleção de unidade e seções operacionais. |
| `src/styles/monitoring.css` | Visualizações e páginas analíticas (gráficos SVG, categorias com barra de disponibilidade, ranking, franquias master-detail, alertas e upload admin). |
| `src/styles/ifood-official.css` | Área Gestão iFood (API): barra de contexto da unidade, strip de KPIs da Disponibilidade, grid equilibrado de filtros, acordeão de Cardápio, modais de confirmação, cartões de resultado e cartões responsivos no celular. |
| `src/styles/navigation-brand.css` | Agrupamento da navegação e marca gráfica dinâmica por tema (`src/config/brand-themes.js`). |
| `src/styles/auth-v2.css` | Abas, formulários e banners alinhados aos tokens centrais. |

### Componentes reutilizáveis adicionados/evoluídos

- `Card.jsx`, `Kpi.jsx`, `Pill.jsx` (migrados para tokens + `tabular-nums`).
- `EmptyState.jsx`, `PageHeader.jsx`, `Skeleton.jsx` (estados vazios, cabeçalhos executivos e skeletons de carregamento no `Suspense`).
- `Gauge.jsx`, `HBar.jsx`, `Donut.jsx`, `Ring.jsx` (proporções refinadas, `tabular-nums`, acessibilidade `aria-label` e cores de trilho baseadas em tokens).

## 3. Identidade dinâmica por marca

- Centralizada em `src/config/brand-themes.js` (Ital in House `#C8102E`, Fast Food Caipira `#E76F19`, City Burger `#1769E0`, Green `#16845B`).
- Aplicada automaticamente ao contêiner do portal quando o franqueado escolhe sua unidade, quando o administrador filtra uma marca na barra de escopo (`BrandScopeBar`) e na área `Gestão iFood` conforme a unidade selecionada (`IFoodWorkspace`).
- Cores semânticas (`ok`, `warn`, `danger`, `info`, `purple`, `orange`, `neutral`) permanecem fixas em todas as marcas.

## 4. Melhorias por área

- **Navegação (`PortalHeader.jsx`):** botão de recolher/expandir no desktop (persistido em `localStorage`), ritmo vertical otimizado para exibir todos os grupos sem aperto e barra móvel de duas linhas com pílulas legíveis e tocáveis.
- **Dashboard (`NetworkPage`, `DashPage`):** cabeçalho compacto, barra de saúde geral proporcional, remoção de emojis em títulos/listas e alertas padronizados.
- **Categorias (`CatPage`):** barra proporcional de disponibilidade por linha, destaque visual para categorias críticas (`> 50%` pausadas), correção de contraste de badges e acessibilidade por teclado.
- **Itens Pausados (`ItemsOverviewPage`, `DailyItemsMatrix`, `FranchiseCatalogPage`):** barra de proporção ativo × pausado na tabela, matriz diária histórica preservada integralmente com melhor contraste e leitura.
- **Ranking, Franquias, Potencial, Forneria e Alertas:** substituição de emojis por medalhas tipográficas/ícones SVG, barras de disponibilidade inline no Ranking, layout responsivo master-detail em Franquias e correção total de modo escuro nos filtros/regras de exclusão de Alertas.
- **Gestão iFood (`Disponibilidade`, `Cardápio`, `Gestão da Loja`, `Integrações`, `Homologação`):** strip de KPIs no topo da Disponibilidade, barra de filtros em linha única responsiva, barra de contexto da unidade com indicador de marca, diferenciação clara entre situação atual e configurações na Gestão da Loja, correção de cor do texto de turnos no cartão de sucesso da agenda e cartões móveis sem rolagem horizontal.
- **Administração (`AdminPage`, `ManagementPage`, `FranchiseFeedbackPage`):** dropzone padronizado, KPIs unificados e eliminação de estilos inline obsoletos.
