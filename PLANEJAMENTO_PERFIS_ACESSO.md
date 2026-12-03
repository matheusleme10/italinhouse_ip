# Perfis de acesso — planejamento (sem implementação nesta etapa)

**Escopo desta etapa: somente planejamento.** Não há nova tabela, nenhum relacionamento N:N, nenhuma alteração no PostgreSQL nem no sistema de login. O login individual (`AUTH_V2_ENABLED`) permanece desligado e o login antigo continua em uso. A gestão completa de usuários será retomada **depois da homologação do iFood**.

## 1. O que já existe e será reaproveitado

A tabela `dados_ifood.usuarios_portal` já traz o necessário: cadastro individual, `role`, `id_unidades bigint[]`, `permissoes JSONB`, controle de sessão e primeiro acesso. O código do login individual (`backend/auth_v2/`) já resolve papéis e permissões, sempre negando por padrão:

- **Papéis canônicos** (`roles.py`): `superadmin`, `administrador`, `gestor_rede`, `franqueado`, `gerente_loja`, `funcionario`. O valor bruto do banco passa por um catálogo (`admin`/`ADMIN` → `administrador`); valor desconhecido = sem acesso.
- **Escopo por unidade** (`permissions.py`): `id_unidades` é a única fonte das unidades do usuário e é reavaliada a cada requisição; só entram unidades ativas e com loja validada. Administrador e superadmin veem tudo; `gestor_rede` sem unidades vinculadas também.
- **Permissões** (códigos já definidos): de unidade (`dashboard.ver`, `itens.ver`, `historico.ver`, `alertas.ver`, `ranking.ver`, `ranking.pares_nomeados`, `financeiro.ver`, `potencial.ver`, `precos.ajustar`, `ifood.consultar`, `ifood.disponibilidade.alterar`…) e de rede (`rede.ver`, `sync.disparar`, `dados.enviar`, `auditoria.ver`, `ifood.administrar`, `config.critica`…). Exceções individuais vêm do JSONB `permissoes` (grant/deny, nunca para permissões críticas).

## 2. As duas experiências

| | Administrador | Franqueado e colaboradores |
|---|---|---|
| Papéis | `superadmin`, `administrador` (e `gestor_rede` para leitura de rede) | `franqueado`, `gerente_loja`, `funcionario` |
| Ponto de partida | Visão geral das marcas e unidades (Dashboard) | **Seleção das unidades às quais o usuário tem acesso** (`id_unidades`); sem unidade válida, nada é entregue |
| Monitoramento | Completo, com filtros de marca, unidade e período | Indicadores da unidade selecionada (Dashboard, Itens Pausados, Categorias, Alertas; Potencial e financeiro conforme permissão) |
| Gestão iFood (API) | Cardápio, Disponibilidade, Gestão da Loja | Somente as operações autorizadas na unidade (consultar; pausar/reativar só com `ifood.disponibilidade.alterar`, hoje desligada) |
| Administração | Atualizar Dados, Logs e Auditoria, Integrações, Homologação iFood, usuários | Não visível |
| Ranking | Completo | Posição da própria unidade e comparativos permitidos (`ranking.pares_nomeados` controla se nomes de terceiros aparecem); nunca dados detalhados de outras unidades |

O menu agrupado desta etapa já separa o que é de cada experiência: **Visão geral/Monitoramento** (comum, filtrado por permissão), **Gestão iFood** (por permissão) e **Administração** (somente administradores). O franqueado continua com a lista simples atual até a etapa de perfis.

## 3. Identidade visual por perfil e unidade

O tema da marca (cores, logo, nome, contexto) já é aplicado quando o franqueado escolhe marca e unidade. Na etapa de perfis: (a) o franqueado com unidades de marcas diferentes troca de tema ao trocar de unidade; (b) o administrador vê a identidade padrão e o tema da marca quando filtra uma marca; (c) as páginas iFood passam a usar a marca da unidade selecionada. Tudo via `src/config/brand-themes.js`.

## 4. Pré-requisitos e decisões para a etapa de implementação

1. **Homologação do iFood concluída** e a loja de teste substituída pelas lojas reais com a política de escrita definida (hoje: só loja de teste, Preview, flag desligada).
2. **Mapeamento unidade ↔ loja do iFood** validado (o escopo só entrega unidades com loja validada). É o que permite o franqueado ver o Cardápio e a Disponibilidade apenas das suas lojas.
3. **Quem pode pausar/reativar** em produção: papel mínimo, se exige dupla confirmação e quais lojas. Esta etapa não decide; apenas a permissão `ifood.disponibilidade.alterar` já está reservada e desligada por padrão.
4. **Ranking comparativo**: definir o que o franqueado pode ver de outras unidades (posição, nome, indicadores agregados) e ligar `ranking.pares_nomeados` conforme a decisão.
5. **Logo oficial** de Fast Food Caipira, City Burger e Green (pendente; hoje monograma na cor oficial).
6. **Ativação do login individual**: rollout gradual por usuário, com o login antigo mantido até a validação; só depois da homologação e com a sua autorização.

## 5. Fora do escopo agora

Novas tabelas, relacionamentos N:N, alteração do login, criação/importação de usuários, mudanças no PostgreSQL e ativação do login individual.
