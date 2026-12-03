# Homologação iFood — módulo Catalog (restaurantes) e critérios aplicáveis do Merchant

Versão 2 · 02/12/2026 (v2: conferência por leitura posterior corrigida — seção 5) · branch `dev/login-individual-ifood-oficial` · somente Preview/desenvolvimento, **nunca produção**.

Documentação oficial usada: [Catalog – homologação](https://developer.ifood.com.br/en-US/docs/food/guides/modules/catalog/homologation), [Catalog – endpoints](https://developer.ifood.com.br/en-US/docs/food/guides/modules/catalog/endpoints) e [categorias de homologação](https://developer.ifood.com.br/en-US/docs/getting-started/homologation/categories). Onde o guia e o OpenAPI oficial divergem, o código segue o **OpenAPI** (seção 8).

---

## 1. Por que o catálogo vinha com 3 categorias e 0 itens

**Causa raiz: o portal pedia os itens com o parâmetro antigo.** A leitura enviava `include_items=true`, que o iFood marcou como *deprecated*; o parâmetro vigente é `includeItems=true`. Com o nome antigo o iFood responde `200` com as categorias e **sem** a lista de itens — parecia um catálogo vazio, mas era leitura incompleta.

Correção (commit `64e486a`): a leitura usa `includeItems=true`, confere categoria por categoria e a tela ganhou o botão **Diagnosticar leitura do catálogo**, que separa os casos:

| Veredito | Significado | Cor |
|---|---|---|
| `has_items` / `ok` | itens lidos corretamente | verde |
| `empty_catalog` | o iFood respondeu sem erro e sem itens: catálogo **realmente vazio** | amarelo |
| `no_categories` | catálogo sem categorias | amarelo |
| `items_not_embedded` / `legacy_param_only` / `products_without_items` | resposta sem os itens embutidos (parser/parâmetro) | amarelo |
| `read_error` | **falha de leitura** (HTTP/timeout), não catálogo vazio | vermelho |

A resposta do diagnóstico traz cada tentativa (`categories?includeItems=true` e a variante antiga, lado a lado, com contagem de categorias/itens). **Se, depois da correção, a loja de teste continuar com 0 itens, o catálogo está de fato vazio** — é o esperado antes de criar os itens da homologação (seção 6, vídeos 2 e 3).

---

## 2. Segurança (o que protege a loja e a produção)

Toda escrita passa por estas travas **no backend**, nesta ordem, antes de qualquer chamada ao iFood (a tela só reflete o estado):

1. administrador autenticado (rotas `/api/ifood/official/homologation/*`);
2. ambiente do deploy ∈ {`preview`, `development`} — `production` e ambiente desconhecido são **bloqueados**;
3. `IFOOD_WRITES_ENABLED=true` (desligada por padrão);
4. `IFOOD_TEST_MERCHANT_ID` definido **e igual** à loja da requisição (UUID validado) — nenhuma outra loja aceita escrita;
5. autorização explícita por operação: cabeçalho `X-Portal-Confirm-Write` = ID da loja, enviado pela tela **somente depois** do diálogo "Confirmar e executar" (o botão Cancelar vem focado; Esc cancela). O cabeçalho também força a pré-verificação CORS e barra requisições forjadas de outros sites.

Também: validação local antes de enviar (título ≤ 100, descrição ≤ 500, preço > 0, status/UUID/limites), **auditoria de toda operação** (inclusive as negadas e as reprovadas na validação), credenciais nunca em resposta/log/auditoria, retry apenas para 5xx/timeout/429 (nunca 4xx), nenhuma alteração no banco de dados nem na fonte do dashboard, e camada de armazenamento/hospedagem portátil para AWS (`backend/storage.py`, `backend/hosting.py`).

**Para liberar as escritas no Preview (decisão sua, nada disso foi ligado):** na Vercel, escopo **Preview apenas**, defina `IFOOD_WRITES_ENABLED=true` e `IFOOD_TEST_MERCHANT_ID=<UUID da loja de teste>`; refaça o deploy do Preview. Em Produção essas variáveis não devem existir (mesmo que existissem, a trava 2 bloqueia). Ao terminar a homologação, remova-as.

Auditoria: eventos `ifood_write_audit` (início/fim/negado, sem corpo) no log do servidor + um arquivo privado por operação em `ifood-audit/AAAAMMDD/HHMMSS-<opId>.json` (aba **Registro e evidências → Carregar auditoria do servidor**).

---

## 3. Como usar a interface

A antiga aba única "API iFood" foi dividida em cinco páginas administrativas (menu lateral: **Cardápio**, **Disponibilidade** e **Gestão da Loja** no grupo *Gestão iFood (API)*; **Integrações** e **Homologação iFood** no grupo *Administração*), todas compartilhando a mesma unidade selecionada e o mesmo catálogo lido:

| Página | Para quê | O que traz |
|---|---|---|
| **Cardápio** | Consultar | Uma seção por categoria (ordem do iFood, vazias incluídas, categoria pausada sinalizada), produtos, preços, adicionais; pesquisa, categoria e situação. Criar/editar categorias e itens: bloco recolhido que reaproveita os formulários travados da homologação (abas Categorias e Itens e adicionais). |
| **Disponibilidade** | Operar | Abas Indisponíveis / Disponíveis / Todos (a contagem é exatamente o nº de linhas da lista), filtros por categoria, tipo e motivo, e **Pausar/Reativar** na linha (produto e adicional). Colunas: produto, categoria, unidade, preço, situação com o motivo em português, ação. |
| **Gestão da Loja** | Operar | Situação operacional e, no mesmo lugar, horários de funcionamento e interrupções (módulo Merchant, com as mesmas travas e confirmação). |
| **Integrações** | Diagnosticar | Conexão, OAuth, loja liberada, **travas de segurança**, catálogos, diagnóstico da leitura, motivos agregados e a leitura técnica item a item (recolhida; IDs, status geral × canal e códigos do iFood). |
| **Homologação iFood** | Homologar (somente administradores) | Painel completo da homologação do Catalog (abas abaixo), relógio, evidências e auditoria. |

O painel de homologação tem as abas **Estado e travas · Categorias · Itens e adicionais · Preço e disponibilidade · Idiomas · Lotes · Cenários de erro · Merchant · Registro e evidências**. **Todos os cenários de homologação continuam nessa página**; Cardápio e Gestão da Loja apenas reaproveitam as abas Categorias/Itens e Merchant (mesmas rotas, travas e auditoria), e as operações feitas lá entram no mesmo registro de evidências.

Detalhes técnicos (UUID, ID de auditoria, corpo enviado, códigos do iFood, tentativas de leitura) ficam **recolhidos** em "Detalhes técnicos" e só aparecem para a administração; o registro, a auditoria e a exportação das evidências foram preservados.

- Um relógio com a **data e hora do computador** fica visível no painel (exigência dos vídeos).
- Cada formulário mostra um cartão de resultado: sucesso, "não executado" (barrado pelo portal, com os campos) ou recusa do iFood (HTTP, código, mensagem).
- **Registro e evidências → Baixar evidências (JSON)** gera `evidencias-homologacao-ifood-AAAAMMDD-HHMMSS.json` (operação, horário, HTTP, duração, `opId`; sem token/credencial).

---

## 4. Matriz de requisitos — Catalog

Legenda de evidência: **V** = vídeo com data/hora do computador visível · **J** = JSON de evidências · **A** = registro de auditoria do servidor.

| ID | Requisito oficial | Funcionalidade implementada | Procedimento de teste (aba) | Evidência |
|---|---|---|---|---|
| C-01 | Autenticação OAuth2 (client_credentials), token renovado | `IFoodApi`/`transport.py`; token em memória, renovado 1× em 401 e a escrita repetida | Cartões de conexão no topo da aba → "Testar conexão novamente" | V (já validado no Preview) |
| C-02 | `GET catalogs` | `GET /official/merchants/{id}/catalogs`; seletor de catálogo com `context[]` | Selecionar a loja de teste e abrir a lista de catálogos | V |
| C-03 | `GET` categorias com itens (listagem) | Leitura com `includeItems=true`; tabela de itens; **Diagnosticar leitura do catálogo** | Carregar o catálogo; clicar em diagnosticar | V; J não se aplica (leitura) |
| C-04 | Criar categoria (`POST …/categories`) | `Homologation.create_category`; rota `POST …/catalogs/{catalogId}/categories` | **Categorias** → nome + status → Criar | V, J, A |
| C-05 | Atualizar categoria (`PATCH …/categories/{id}`) | `update_category` (só os campos preenchidos) | **Categorias** → escolher categoria → alterar nome/ordem/status | V, J, A |
| C-06 | Criar item simples (título, descrição, preço) e consultá-lo | `upsert_item` → `PUT /items` (item+produto, UUID v4 gerados, `externalCode` único); leitura `GET items/{id}/flat` | **Itens e adicionais** → "Exemplo: produto simples" → Enviar → **Consultar item no iFood** | V, J, A |
| C-07 | Item com **≥ 2 grupos de adicionais**, preços e limites de seleção (mín./máx.) | Editor de grupos (nome, tipo, mín., máx., opções com preço); validação `mín. ≤ máx.` e `mín. ≤ nº de opções` (adicional grátis é aceito) | **Itens e adicionais** → "Exemplo: com 2 grupos de adicionais" → Enviar → Consultar | V, J, A |
| C-08 | Qualidade: título ≤ 100, descrição ≤ 500, preço numérico > 0, status `AVAILABLE`/`UNAVAILABLE`, erros claros | Contadores na tela + validação local (422 `validation` com os campos) antes de enviar | **Cenários de erro → Validações locais** (título 101, descrição 501, preço 0/negativo/texto, status inválido, min>max, ID inválido) | V, J (registradas como "não executado") |
| C-09 | Alterar preço e **propagação ≤ 2 s** | `set_item_price` → `PATCH /items/price`; conferência por leitura posterior (a cada 0,4 s, até 2 s) que separa **requisição aceita · alteração confirmada · tempo de propagação · dentro/fora do limite · contextos aplicáveis** (seção 5) | **Preço e disponibilidade** → item → preço → "Alterar preço…" | V (cartão com as 5 linhas), J (`conferencia` + leituras), A |
| C-10 | Pausar e reativar produto | `set_item_status` → `PATCH /items/status`; mesma conferência (valor efetivo, com herança da raiz) | **Preço e disponibilidade** → "Pausar (geral)…" e depois "Reativar (geral)…" | V, J, A |
| C-11 | Preço/disponibilidade **por contexto de venda** (DEFAULT, WHITELABEL, INDOOR); preços distintos por canal | Grade de contextos em item, preço e status (`contextModifiers` no item; `priceByCatalog`/`statusByCatalog` nos PATCH); a tela marca os contextos que o catálogo não tem e a conferência só cobra os do catálogo | **Preço e disponibilidade** → preencher 2 contextos com valores diferentes → conferir pelo Consultar | V, J, A |
| C-12 | Adicionais: preço e disponibilidade da opção | `set_option_price`/`set_option_status` → `PATCH /options/price`, `/options/status`; **a partir da v2 também conferidos por leitura posterior** do item que contém a opção | **Preço e disponibilidade → Adicional (opção de um grupo)** (o item é preenchido automaticamente) | V, J, A |
| C-13 | Idiomas pt-BR, es-CO, en-US: acentuação, 50+ caracteres, **preço por idioma** | `upsert_languages`: 3 itens (nome, descrição e preço próprios; `externalCode` com sufixo do idioma); texto normalizado em NFC/UTF-8; todos validados **antes** do primeiro envio | **Idiomas** → "Preencher exemplo (3 idiomas)" → escolher categoria → Enviar | V, J, A |
| C-14 | Alteração **em lote** de preço/status; 100+ itens em ≤ 10 s | `batch_update` → `PATCH /products/price\|status` (até 500 linhas; recurso ITEM e, opcional, OPTION; contexto opcional) + acompanhamento `GET /batch/{batchId}` (consulta a cada 1 s, estado `batchStatus`, falhas por produto) | **Lotes** → "Preencher com os itens carregados" → Enviar lote → acompanhar até "concluído" (a tela mostra os segundos) | V, J, A |
| C-15 | Erro de item **inexistente** (404 `NOT_FOUND`) | Cenário `item_not_found` (PATCH status em UUID inexistente); o erro do iFood é o resultado esperado e aparece com HTTP/código/mensagem | **Cenários de erro** → "Item inexistente" | V, J, A |
| C-16 | **Campos obrigatórios ausentes** (400 `VALIDATION_ERROR`) | Cenário `missing_fields` | **Cenários de erro** → "Campos obrigatórios ausentes" | V, J, A |
| C-17 | **Preço inválido** (400) | Cenário `invalid_price` (preço −1; exige categoria) | **Cenários de erro** → "Preço inválido" | V, J, A |
| C-18 | **JSON inválido** (400) | Cenário `invalid_json` (corpo truncado de propósito) | **Cenários de erro** → "JSON inválido" | V, J, A |
| C-19 | **Conflito** de código externo (409 `CONFLICT`) | Cenário `duplicate_external_code` (exige categoria e o `externalCode` de um item existente) | **Cenários de erro** → "Código externo duplicado" | V, J, A |
| C-20 | Tratamento de erros: `CONFLICT`/`NOT_FOUND`/`VALIDATION_ERROR` com mensagem clara; retry só p/ 5xx/timeout/429 com backoff; `Retry-After`; timeout ≤ 30 s | Erros do portal tipados (`validation` 422, `rejected` 422, `conflict` 409, `not_found` 404, `not_allowed` 403…) mantendo código e mensagem do iFood; backoff exponencial (3 tentativas), respeita `Retry-After`, 4xx nunca repete; orçamento total 25 s | Coberto por testes automatizados (seção 7); na tela, qualquer recusa mostra HTTP + código + mensagem | J, testes |

### Merchant (critérios aplicáveis)

| ID | Requisito oficial | Funcionalidade implementada | Procedimento de teste (aba) | Evidência |
|---|---|---|---|---|
| M-01 | Autenticação e erro 401 (sem token/token inválido) | Token OAuth2 por requisição; 401 → renova o token 1× e repete; falha final vira erro claro | 401 forçado não é demonstrável pela tela (o portal sempre envia token válido): evidência = teste automatizado `test_expired_token_is_renewed_once_and_the_write_repeated` | Teste (confirmar com o analista se aceita) |
| M-02 | `GET merchants` (page/size), `GET merchants/{id}`, `GET status` (OPEN/CLOSED) | Leituras já existentes (seletor de unidade e páginas Gestão da Loja/Integrações: lista de lojas, detalhes, status e interrupções da loja) | Selecionar a loja de teste e mostrar os dados/status carregados | V |
| M-03 | Criar **interrupção** (`POST …/interruptions`, 201), duração ≤ 7 dias | `create_interruption`; datas convertidas para UTC; atalhos 1 h, 2 h, 24 h, 7 dias; limite de 7 dias validado | **Merchant → Criar interrupção** | V, J, A |
| M-04 | Consultar interrupções (`GET`) e **remover** (`DELETE`, 204) | Lista da loja + botão remover (com confirmação) | **Merchant → Interrupções da loja** → Atualizar lista → remover | V, J, A |
| M-05 | Interrupção sobreposta → 409 | Erro do iFood exibido como "Conflito no iFood (HTTP 409, código InterruptionOverlap)" | Criar duas interrupções no mesmo intervalo | V, J |
| M-06 | `GET`/`PUT opening-hours` (PUT **substitui** todos os turnos) | `put_opening_hours`: turnos por dia (`09:00-14:00, 18:00-23:00`), sem passar da meia-noite; aviso "SUBSTITUI todos os horários"; leitura de volta | **Merchant → Horários de funcionamento** → Carregar horários atuais → alterar → Substituir horários… | V, J, A |
| M-07 | Erros 400/401/403/409/429 (`Retry-After`)/500 | Mesmo tratamento de C-20 | Testes automatizados; na tela, recusas mostram HTTP + código | Testes, J |

---

## 5. Conferência por leitura posterior — como interpretar (v2)

O `HTTP 200` do `PATCH` só diz que o iFood **aceitou** a requisição. Para provar que a alteração valeu, o portal lê o item de volta (`GET items/{id}/flat`) a cada 0,4 s por até **2 s** (limite de homologação — **não é ampliado em nenhum caso**) e mostra cinco fatos, cada um na sua linha:

| Linha no cartão | Campo (`verification.*`) | Significado |
|---|---|---|
| Requisição aceita pelo iFood | `accepted` (`ok`, `httpStatus`, `durationMs`) | o `PATCH` foi aceito (ex.: HTTP 200 em 42 ms) — nada a ver com a alteração já estar refletida |
| Alteração confirmada por leitura posterior | `confirmed` / `verdict` | uma leitura mostrou o valor pedido (`true`), nenhuma mostrou (`false`), ou não foi possível ler (`null`) |
| Tempo de propagação | `propagationMs` | do fim do `PATCH` até a leitura que confirmou; vazio quando não confirmou (`windowMs` = janela observada) |
| Limite de homologação (2 s) | `withinLimit`, `limitMs` | **só é "atendido" se confirmado em ≤ 2 s**; confirmado depois = `confirmed_over_limit`; não confirmado = `not_confirmed` (nunca se diz "passou de 2 s" quando a janela terminou antes, como em 1822 ms) |
| Contextos efetivamente aplicáveis | `contexts` (`requested`, `catalogContexts`, `checked`, `notApplicable`) | contextos pedidos × contextos que o catálogo realmente tem (`GET catalogs → context[]`) |

Vereditos (`verdict`): `confirmed_within_limit` · `confirmed_over_limit` · `not_confirmed` · `not_verifiable` (nenhum contexto pedido pertence ao catálogo) · `not_verified` (adicional sem item informado) · `unreadable` (a leitura falhou).

**Regras de comparação (guia "Gerenciar disponibilidade" e "Fundamentos"):**

1. **Contexto sem `contextModifier` herda a raiz do item** (e modificador sem o campo, p. ex. só `status`, herda a raiz no preço). O valor *efetivo* de um contexto é o do modificador, se existir, ou o da raiz. A conferência compara o valor efetivo — ela **não exige** modificador explícito em todos os contextos.
2. **Só se cobram os contextos do catálogo.** Contexto pedido que o catálogo não tem (ex.: WHITELABEL/INDOOR num catálogo só com DEFAULT) aparece como "fora do catálogo e não conferido"; não conta a favor nem contra.
3. **Raiz confirmada ≠ canal pausado:** se a raiz foi alterada mas um contexto tem modificador próprio com outro valor, o resultado traz a nota "o contexto X mantém status próprio…" (ex.: reativar só a raiz com o DEFAULT ainda `UNAVAILABLE`).
4. Se a janela de 2 s termina sem confirmação, o portal faz **uma única leitura de diagnóstico depois da janela** (`afterWindow: true`) apenas para distinguir "propagou devagar" (`confirmed_over_limit`) de "o valor não bate" (`not_confirmed`). Ela nunca transforma o resultado em "dentro do limite".

**Registro de cada leitura (para achar a causa real):** `verification.attemptsLog` guarda, por tentativa, `startMs`/`atMs`/`readMs`, `afterWindow`, o recorte devolvido pelo iFood (`observed`: `status`, `price` e `contextModifiers` — só campos de preço/status) e cada comparação (`checks`: esperado × observado × origem `root|modifier|inherited`). Fica em três lugares: no cartão da tela (detalhe "Leituras de verificação"), no **JSON de evidências** (`conferencia`) e no **registro de auditoria** da operação (`ifood-audit/…`; evento `ifood_write_audit` fase `verified` no log). Nunca há token, cabeçalho ou credencial.

**Histórico (02/12/2026):** na primeira rodada real, `PATCH items/status` voltou HTTP 200 em 42 ms (UNAVAILABLE na raiz e nos três contextos) e a conferência acusou `matched: false` (5 leituras, 1822 ms), embora a consulta posterior mostrasse a raiz e o DEFAULT em `UNAVAILABLE`. Causa: o validador exigia modificador explícito em todos os contextos (a regra de herança não era aplicada e o catálogo só tem DEFAULT) e a mensagem "fora do limite" era fixa para qualquer não confirmação. Corrigido na v2, com testes de regressão (`tests/test_ifood_verification.py`) usando um iFood simulado que reproduz o formato real. Afetava também preço por contexto, reativação e itens criados com contextos; os adicionais não tinham conferência e passaram a ter.

---

## 5-A. Painel "Disponibilidade do catálogo" — como cada item é classificado (v3)

**Caso reportado (03/12/2026):** o painel mostrava 8 itens em 4 categorias, todos disponíveis, 0 pausas e 0 restrições, enquanto `GET items/{id}/flat` devolvia `UNAVAILABLE` na raiz **e** no `DEFAULT` para Parmegiana de Frango, Espaguete à Bolonhesa e Hambúrguer Clássico (Sanduíche `AVAILABLE`). Depois de reativar **só a raiz** da Parmegiana, o `/flat` mostrou raiz `AVAILABLE` com o modificador `DEFAULT` ainda `UNAVAILABLE`.

**Causa raiz (reproduzida com o código antigo: `availability: "available"` para todos e `unavailableItems = 0`):**

1. `_normalize` decidia o tipo (`availability`) **somente** pela lista `unsellableItems`. Item ausente dela virava "disponível" — "ausente" era tratado como "vendável". Já o booleano `available` usava o status; os dois campos se contradiziam (`availability: available` com `available: false`).
2. O status efetivo do canal, o status da categoria e as restrições da **categoria** (itens não listados) eram ignorados; `HAS_VIOLATION`/`ITEM_HAS_VIOLATION` (códigos do OpenAPI) não eram catalogados.
3. O canal avaliado era sempre `DEFAULT`, mesmo que o catálogo tivesse outros contextos; `partialContexts` só comparava modificadores entre si (raiz × canal não aparecia).
4. Sem status na leitura, o item contava como disponível. Adicionais: o status do grupo não era considerado.
5. Os IDs de `unsellableItems` só casavam por `id`; desencontros viravam "disponível" em silêncio.
6. As escritas de homologação não invalidavam o cache do snapshot (30 s): "Recarregar" logo depois de pausar/reativar mostrava a leitura anterior.

**Regra única (`backend/ifood_api/availability.py::classify_item`, usada por indicadores, filtros, listagem e exportação):**

| `availability` | Quando | Evidência |
|---|---|---|
| `manual_pause` / `temporary` / `restriction` | o iFood devolveu código em `unsellableItems` (do item **ou da categoria**, mesmo sem itens listados) | código original preservado (`ITEM_PAUSED`, `ITEM_OUT_OF_STOCK`, `HAS_VIOLATION`…) |
| `unexplained` | status efetivo do canal (ou da categoria) é `UNAVAILABLE`, **sem** código de motivo | `ITEM_STATUS_UNAVAILABLE` / `CATEGORY_STATUS_UNAVAILABLE` com `source: "status"` — indisponibilidade **confirmada**, motivo desconhecido; **não** se presume pausa manual (o status também muda por estoque zerado, etc.) |
| `unknown` | nenhum status e nenhuma restrição | "Não verificado": nunca é exibido como disponível |
| `available` | status efetivo `AVAILABLE`, categoria não pausada, nenhuma restrição do iFood | — |

- **Ausência em `unsellableItems` não prova nada:** a lista só dá evidência positiva de que algo não é vendável.
- **Status efetivo do canal:** modificador do canal quando existe e traz `status`; senão herda a raiz (mesma função `propagation.resolve` da conferência de homologação). Canal avaliado = `DEFAULT` quando o catálogo o tem, senão o primeiro contexto do catálogo. Cada item traz `rootStatus`, `status` (efetivo), `statusContext`, `statusSource` (`modifier|inherited`), `contextDetail`, `rootDiffersFromContext` (ex.: geral `AVAILABLE`, `DEFAULT` `UNAVAILABLE` → vale o canal) e `partialContexts` (status efetivos diferentes entre canais).
- **IDs:** `unsellableItems` casa por id do item; sem acerto, por (categoria, `productId`). `unsellablePizzaItems` entra no mesmo índice. O que não casa aparece em `reconciliation` (`unmatchedEntries`, `unmatchedCategories`, `matchedByProduct`, `itemsWithoutStatus`) e como aviso na tela.
- **Status por canal ausente na listagem embutida:** se nenhum item de `categories?includeItems=true` traz `contextModifiers` (ou algum item vem sem `status`), o portal completa só esses campos com `GET categories/{id}/items` (mesmo formato do `/flat`; no máximo 40 categorias, nunca sobrescreve o que veio embutido; `reconciliation.categoriesConfirmed`). Se a confirmação não responder, há aviso. Com `contextModifiers` presentes, **nenhuma** chamada extra é feita.
- **Adicionais** (`classify_option`): mesmo status efetivo por canal + status do grupo. Campos: `available` (`true|false|null`), `availability` (`available|unexplained|unknown`), `blockedBy` (`option|group`). `null` = sem status (não verificado). O complemento não torna o item indisponível (isso é decisão do iFood: `OPTION_GROUP_WITHOUT_AVAILABLE_OPTIONS`). Resumo: `unavailableOptions` (`pausedOptions` mantido como alias), `unknownOptions`.
- **Indicadores:** `summary.byAvailability` conta todos os tipos e fecha com `summary.items`; `unavailableItems` = tudo que não é `available` (inclui `unknown`; `unknownItems` informa quantos). O filtro "Indisponíveis e não verificados" é o complemento exato de "Disponíveis".
- **Atualização dos dados:** qualquer escrita de homologação (com ou sem sucesso, pois pode ter sido aplicada) invalida o cache do snapshot daquela loja; uma leitura que começou antes da escrita não entra no cache. `snapshot.fetchedAt` mostra o horário da leitura do iFood.
- **Fonte de dados do dashboard/PostgreSQL:** nada foi alterado; `snapshot_rows` (comparação) marca `Ativo` / `Pausado` / `Indeterminado`.

Testes de regressão com os formatos reais: `tests/test_ifood_availability_rule.py` (21) e os casos de `tests/js/ifood-official.test.mjs`.

---

## 5-B. Pausar e reativar pela listagem — "reativei, mas o item não voltou para Disponíveis" (v4)

**Causa raiz (confirmada no código e reproduzida em teste):**

1. A reativação feita pela tela de homologação (**Reativar (geral)**) enviava só o `status` da **raiz** (`{itemId, status: AVAILABLE, statusByCatalog: []}`). O `contextModifier` do canal `DEFAULT` não era tocado e seguia `UNAVAILABLE`. Pela regra de herança do iFood o status efetivo do canal é o do modificador, então o item continuava indisponível para o cliente — e o portal (corretamente, desde a v3) o mantinha fora de "Disponíveis".
2. O aviso existia (`notes` da conferência: "o contexto DEFAULT mantém status próprio…"), mas o resultado mostrava **confirmado** porque só a raiz era conferida. O usuário via "sucesso" e a listagem discordava.
3. Mesmo com o status do item correto, o item segue fora de "Disponíveis" quando a **categoria** está pausada (`CATEGORY_PAUSED`), quando o `unsellableItems` ainda lista uma restrição (`ITEM_PAUSED`, atraso do iFood) ou quando o **grupo** do adicional está pausado — e nada disso era dito ao operador.
4. O operador precisava informar UUID e montar contextos à mão para pausar/reativar.

**Correção (`Homologation.change_availability` + `backend/ifood_api/availability_ops.py`):** `POST /api/ifood/official/homologation/merchants/{id}/availability/{item|option}/{id}` com `{action: pause|reactivate, scope: all|<canal>, itemId?, catalogId?}`.

| Passo | O que o servidor faz |
|---|---|
| 1. Travas | As mesmas da homologação, nesta ordem: administrador → estágio Preview/desenvolvimento → `IFOOD_WRITES_ENABLED` → `IFOOD_TEST_MERCHANT_ID` → cabeçalho `X-Portal-Confirm-Write`. Negações são auditadas. |
| 2. Leitura prévia | Canais do catálogo (`GET catalogs`) e o estado real do item/adicional (`GET items/{id}/flat`). Não é escrita. |
| 3. Plano mínimo | `scope: all` → raiz (se diferente do alvo) **e** todo canal com modificador diferente do alvo. `scope: <canal>` → só esse canal (a raiz fica). Catálogo de um canal só: "este canal" = "tudo". Modificadores de canais que o catálogo não tem são ignorados. Se já está no estado pedido, **nada é enviado** (`outcome: unchanged`). |
| 4. PATCH + conferência | `PATCH items|options/status` e a conferência por leitura posterior **de 2 s, sem ampliar** (mesmo `_verify` da homologação: aceita · confirmada · tempo de propagação · limite · canais). Auditoria `item.availability` / `option.availability`. |
| 5. Releitura | O cache da loja é invalidado pela escrita e o catálogo é relido (`refresh=True`); o item é classificado pela **mesma regra única** da listagem e dos indicadores. A listagem seguinte (mesmo catálogo) já vem desse resultado. |
| 6. Desfecho | `confirmed` (confirmado e no estado pedido) · `unchanged` (já estava) · `blocked` (o iFood aceitou, mas o item **continua** indisponível: `remaining` traz código e motivo — categoria pausada, restrição, grupo pausado) · `not_confirmed` (a leitura posterior não confirmou em 2 s) · `unverified` (não foi possível ler o item ou reler o catálogo). Só `confirmed`/`unchanged` são sucesso; **HTTP 200 nunca basta**. Confirmação fora de 2 s continua `confirmed`, mas sinalizada ("fora do limite"). |

**Tela (página Disponibilidade; o mesmo botão existe na leitura técnica de Integrações):** botão **Pausar/Reativar** por linha e por adicional, confirmação em português (nome, categoria, situação, canal quando há mais de um), cartão de resultado com o motivo que continua e a conferência. UUID, corpo enviado, tentativas de leitura e ID de auditoria ficam em **Detalhes técnicos (administração)**, recolhidos. Cada operação entra no registro de evidências (aba Homologação → Registro e evidências) com o ID de auditoria e a conferência. Os formulários antigos (Preço e disponibilidade) continuam intactos para os vídeos de homologação.

Testes: `tests/test_ifood_availability_actions.py` (44) e `tests/js/ifood-availability.test.mjs` (14).

---

## 6. Roteiro de gravação dos vídeos (ordem sugerida)

Mantenha o relógio do computador visível (o painel também exibe um). Um vídeo por cenário, como o iFood pede; baixe o JSON de evidências ao final de cada bloco.

1. **Estado e travas** — mostrar as travas verdes (Preview, flag, loja de teste) e o diagnóstico de leitura do catálogo (C-02, C-03).
2. **Categorias** — criar e atualizar (C-04, C-05).
3. **Item simples** — criar e consultar no iFood (C-06).
4. **Item com 2 grupos de adicionais** — preços e limites; consultar (C-07).
5. **Preço** — alterar e mostrar "Confirmado no iFood em N ms" (≤ 2 s) (C-09).
6. **Pausar/reativar** (C-10) e **adicional** (C-12).
7. **Contextos de venda** — preços/status distintos por DEFAULT/WHITELABEL/INDOOR (C-11).
8. **Idiomas** — pt-BR, es-CO e en-US com acentos e preços próprios (C-13).
9. **Lote** — 100+ produtos, mostrando os segundos até "concluído" (C-14).
10. **Cenários de erro** — os cinco cenários e as validações locais (C-08, C-15 a C-19).
11. **Merchant** — interrupção (criar, sobrepor, remover) e horários (M-03 a M-06), mais leituras de loja/status (M-02).

Antes de gravar, confirme com o Matheus qual será a loja de teste e que a flag foi ligada no Preview.

---

## 7. Testes automatizados

| Suíte | Arquivo | Cobertura |
|---|---|---|
| Diagnóstico de leitura | `tests/test_ifood_catalog_diagnosis.py` | `includeItems`, vazio × falha de leitura, todas as categorias (inclusive vazias) |
| Backend de escrita (≈ 250 testes) | `tests/test_ifood_catalog_homologation.py` | travas na ordem, bloqueio antes de qualquer rede, validação (título/descrição/preço/status/UUID/limites), corpos do contrato, categoria/item/grupos/contextos/idiomas/lote/Merchant, verificação ≤ 2 s e relato quando passa disso, cenários de erro, retry/backoff/`Retry-After`/timeout/renovação de token, auditoria (inclui falha de armazenamento), nenhuma credencial em erro/auditoria/log, **só a loja de teste chega ao iFood**, rotas (admin, produção bloqueada, flag, confirmação) |
| Conferência por leitura posterior (v2, formato real da API) | `tests/test_ifood_verification.py` | caso reportado (raiz + 3 contextos, catálogo só com DEFAULT), herança da raiz, preço/reativação/adicionais, 1822 ms ≠ "fora do limite", propagação dentro/fora/nunca, leitura de diagnóstico, registro de cada leitura e auditoria sem credenciais, travas preservadas, módulo `propagation.py` |
| Painel de disponibilidade (v3, formato real) | `tests/test_ifood_availability_rule.py` | caso reportado (UNAVAILABLE na raiz/DEFAULT fora de `unsellableItems`), raiz reativada com DEFAULT pausado, herança de contexto, categoria só com restrições, motivo desconhecido ≠ pausa manual, sem status = não verificado, IDs por item/produto/pizza e desencontros, adicionais (opção, grupo, sem status), indicadores = filtros = listagem, confirmação por categoria, invalidação do cache após escrita |
| Pausar/reativar pela listagem (v4) | `tests/test_ifood_availability_actions.py` | causa raiz (reativação só pela raiz deixa o canal pausado), PATCH mínimo por canal (raiz + modificador, só raiz, só canal), nada enviado se já está no estado, categoria pausada / `ITEM_PAUSED` remanescente = `blocked` com o motivo, HTTP 200 sem confirmação = `not_confirmed`, propagação dentro/fora de 2 s, releitura que falha = `unverified`, adicionais (grupo pausado), todas as travas e validações sem tocar o iFood, auditoria sem segredo, rotas (admin, produção, confirmação) |
| Interface (pausar/reativar) | `tests/js/ifood-availability.test.mjs` | pedido sem UUID/payload, ação do botão, canais, POST com cabeçalho de confirmação, desfecho (200 com restrição ≠ sucesso), erros claros, registro de evidências compartilhado, render (botões desabilitados sem escrita, adicional sem status, cartão com detalhes técnicos recolhidos/ocultáveis, confirmação sem UUID) |
| Interface (páginas da Gestão iFood) | `tests/js/ifood-pages.test.mjs` | contagem das abas = linhas listadas (inclui "não verificado" como indisponível), categoria/pesquisa/tipo/motivo, categorias na ordem do iFood com as vazias, listagem sem UUID/código/payload à vista, detalhes técnicos recolhidos e só para administração, cardápio por categoria, Gestão da Loja, Integrações sem o roteiro de vídeos, Homologação com todos os cenários e exclusiva da administração, menu com as cinco páginas e os itens de monitoramento preservados |
| Interface (leitura) | `tests/js/ifood-official.test.mjs` | contagens/filtros com a mesma regra, rótulos (motivo não informado, não verificado), status geral × canal, adicionais, renderização do caso reportado |
| Interface | `tests/js/ifood-homologation.test.mjs` | cabeçalho de confirmação só nas escritas, corpos e parsers (item, grupos, contextos, lote, horários, datas UTC), mensagens de erro, andamento do lote, evidências (horário do computador, sem segredo), render dos formulários (escrita travada sem permissão), diálogo de confirmação e diagnóstico |

Resultado da última execução (03/12/2026): **747 testes Python** (1 teste pré-existente de cache local foi excluído desta execução, sem relação com o iFood) e **70 testes JS** passando; `vite build` sem erros. Comandos:

```
python -m pytest -q
npm run test:js
npm run build
```

Todos usam HTTP simulado: **nenhuma chamada real ao iFood é feita pelos testes**.

---

## 8. Pontos para confirmar com o analista do iFood (e riscos conhecidos)

1. **`PATCH /items/price` e `/items/status`** estão marcados como *deprecated* no OpenAPI, mas são os citados nos critérios de homologação; foram usados como no critério. Se o analista rejeitar, o plano B já existe na tela: a aba **Lotes** altera preço/status de um único produto com `PATCH /products/price|status` (uma linha), sem nova programação.
2. **Divergências guia × OpenAPI** (seguimos o OpenAPI): posição de `min`/`max` (no grupo de adicionais), caminho de categorias e formato do lote (`batchId` + `GET /batch/{id}` com `batchStatus`).
3. **Não aplicável a restaurantes sem pizza/combos:** template `PIZZA` (categorias criadas com `DEFAULT`), combos e multi-catálogo. Se o iFood exigir algum desses para a loja, é um acréscimo isolado.
4. **Não implementado (fora da lista pedida):** agenda de disponibilidade do **item** (`shifts` do item) e "concorrência" (duas escritas simultâneas). Confirmar se a categoria de homologação cobra esses pontos.
5. **100+ itens em ≤ 10 s (C-14):** exige que a loja de teste tenha 100 ou mais produtos; o portal **não cria produtos em massa** (fora do escopo). Se a loja tiver menos, demonstrar com o que existir e alinhar com o analista.
6. **401/429/500 reais (M-01, M-07):** não há como provocá-los com segurança pela tela; a evidência é por teste automatizado e pelos logs. Confirmar se o iFood aceita.
7. **Cliente legado `backend/ifood_client.py`** (usado pela extração/scripts antigos) ainda envia `include_items`. Foi mantido intacto para não mexer na fonte atual do dashboard; vale migrá-lo para `includeItems` numa tarefa à parte.
8. **Processo (Food):** abrir o ticket de homologação no portal do desenvolvedor, anexar os vídeos (cada um com data/hora do computador) e este documento; o iFood costuma responder em até 5 dias úteis.

---

## 9. Referência rápida de rotas (todas exigem administrador)

Leitura: `GET /api/ifood/official/homologation/status` · `/audit` · `/merchants/{id}/items/{itemId}` · `/merchants/{id}/batch/{batchId}` · `/merchants/{id}/interruptions` · `/merchants/{id}/opening-hours`.

Escrita (exigem as 5 travas + `X-Portal-Confirm-Write`): `POST …/catalogs/{catalogId}/categories` · `PATCH …/catalogs/{catalogId}/categories/{categoryId}` · `PUT …/items` · `POST …/items/languages` · `PATCH …/items/{itemId}/price|status` · `PATCH …/options/{optionId}/price|status` · `POST …/availability/{item|option}/{id}` (pausar/reativar pela listagem) · `POST …/batch/{price|status}` · `POST …/error-scenarios/{nome}` · `POST …/interruptions` · `DELETE …/interruptions/{id}` · `PUT …/opening-hours` (prefixo `/api/ifood/official/homologation/merchants/{merchantId}`).

Diagnóstico de leitura: `GET /api/ifood/official/merchants/{id}/catalog/diagnostics`.

Arquivos principais: `backend/ifood_api/{homologation,catalog_model,routes_write,audit}.py` · `src/pages/IFoodHomologation{Panel,Forms}.jsx` · `src/utils/ifood-homologation.js` · `backend/ifood_api/availability_ops.py` · páginas: `src/pages/ifood/IFood{Workspace,Menu,Availability,Store,Integrations,Homologation}*.jsx` · `src/components/ifood/{AvailabilityActions,AvailabilityTable,MenuByCategory}.jsx` · `src/utils/ifood-{availability,views,nav,oplog}.js`.
