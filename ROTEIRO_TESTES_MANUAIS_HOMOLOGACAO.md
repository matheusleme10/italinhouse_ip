# Roteiro de testes manuais — homologação iFood (Catalog + Merchant)

Versão 2 · 03/12/2026 (v2: **T-10 e V-12 — agenda de disponibilidade do produto**; nota de concorrência na Vercel em T-08) · branch `dev/login-individual-ifood-oficial` · **somente Preview, somente loja de teste, nunca produção**.

Só está aqui o que **precisa de você**: o iFood de verdade, uma pessoa julgando a tela ou um vídeo com relógio. O resto já roda sozinho (802 testes Python, 95 de interface e 37 de navegador, todos com iFood simulado). A matriz completa está em `HOMOLOGACAO_IFOOD.md` (seções 4-A e 4-B); os códigos `T-` (operação) e `V-` (vídeos) citados lá são estes.

---

## 0. Antes de começar (uma vez)

1. **Liberar as escritas só no Preview.** Na Vercel, escopo **Preview apenas**: `IFOOD_WRITES_ENABLED=true` e `IFOOD_TEST_MERCHANT_ID=<UUID da loja de teste>`. Refaça o deploy do Preview. **Nunca** em Produção. (Decisão sua; nada disso está ligado hoje.)
2. Entre no Preview como **administrador**. Escolha um produto de teste simples, um produto **com adicionais** e uma categoria que possa ser pausada sem atrapalhar a loja.
3. Crie a pasta `Evidencias_Homologacao/2026-12-__/` e salve tudo com o código no nome (`T-03_pausar.mp4`, `V-05_preco.mp4`…).
4. Gravação de tela com **data e hora do computador visíveis** (o painel também mostra um relógio). Windows: `Win + Alt + R`.
5. **Regra de ouro:** se algum botão de escrita aparecer habilitado numa loja que não é a de teste, **pare e me avise**.

**Se algo falhar:** anote a hora, tire print do cartão de resultado **e** de "Detalhes técnicos" aberto, e guarde o ID de auditoria. Não repita a operação antes de me mandar.

---

## Parte 1 — Operação pela listagem e agenda (T-01 a T-10)

### T-01 · Travas e loja liberada
1. **Homologação iFood → Estado e travas.**
2. Em **Disponibilidade**, escolha a loja de teste; depois escolha **outra** loja.

**Esperado:** travas verdes (Preview, escrita ligada, loja de teste). Na outra loja, Pausar/Reativar ficam desabilitados com um texto explicando que ela não é a loja de teste.
**Evidência:** 2 prints (travas; outra loja bloqueada).

### T-02 · Leitura real e coerência (Cardápio × Disponibilidade)
1. Loja de teste → **Disponibilidade**: anote os números dos cartões (Disponíveis / Indisponíveis / Todos).
2. Clique em cada aba e confira que o **número de linhas é igual ao do cartão**. Teste os filtros de categoria, tipo e motivo.
3. Abra **Cardápio**: conte os produtos por categoria; os pausados devem estar sinalizados.
4. **Integrações → leitura técnica:** pegue 1 produto disponível e 1 indisponível e compare "status geral × canal" com a listagem.

**Esperado:** os mesmos números e os mesmos produtos nas três páginas. Quando o iFood não informa o motivo, aparece "Motivo não informado pelo iFood". Nenhum UUID ou código fora de "Detalhes técnicos".
**Evidência:** vídeo de ≤ 1 min passando pelas três páginas; anote qualquer divergência.

### T-03 · Pausar pela listagem
1. **Disponibilidade → Disponíveis**, pesquise o produto de teste.
2. **Pausar** → canal "Todos os canais" → leia a confirmação → **Confirmar e executar**.

**Esperado:** cartão verde **"Pausado e confirmado"**; os botões ficam travados com "Atualizando a lista e os números a partir do iFood…" e depois liberam; o produto sai de **Disponíveis** e entra em **Indisponíveis**; os números mudam (−1/+1) **sem recarregar a página**; o Cardápio mostra o produto sinalizado.
**Evidência:** vídeo contínuo (clique → resultado → números novos). Depois, **Homologação → Registro e evidências → Baixar evidências (JSON)**.

### T-04 · Reativar (o caso que originou a v4)
1. O mesmo produto, em **Indisponíveis** → **Reativar** → "Todos os canais" → **Confirmar e executar**.
2. Em **Integrações → leitura técnica**, confira status geral **e** canal `DEFAULT`.

**Esperado:** **"Reativado e confirmado"**; o produto volta para **Disponíveis** e os números voltam ao valor anterior; raiz e `DEFAULT` em `AVAILABLE`. Se aparecer **"Continua indisponível"** (amarelo), o cartão diz o motivo (restrição, categoria pausada…): é um resultado honesto, não um defeito — registre o motivo.
**Evidência:** vídeo + JSON de evidências.

### T-05 · Reativar com a categoria pausada
1. **Homologação → Categorias:** pause uma categoria de teste.
2. Em **Disponibilidade**, reative um produto dessa categoria.
3. Reative a categoria e recarregue a lista.

**Esperado:** passo 2 → **"Continua indisponível"** com o motivo "categoria pausada"; passo 3 → o produto passa a **Disponíveis**.
**Evidência:** vídeo curto dos três passos.

### T-06 · Adicional
1. Produto com adicionais → **Disponibilidade**, filtro **Adicionais → só com adicional indisponível**.
2. Abra o grupo → **Pausar** um adicional → confirmar → depois **Reativar**.

**Esperado:** "Pausado e confirmado" / "Reativado e confirmado"; a nota "N adicionais indisponíveis" aparece e some; a contagem do filtro acompanha.
**Evidência:** vídeo + JSON.

### T-07 · Tempo de propagação (≤ 2 s)
1. Repita T-03/T-04 **3 vezes**.
2. Em cada cartão, abra **Detalhes técnicos** e anote o tempo de propagação.

**Esperado:** ≤ 2000 ms nas três. Acima disso o cartão sinaliza "fora do limite" — registre e leve ao analista (o portal **não** amplia a janela de 2 s).
**Evidência:** tabela com hora, operação e ms.

### T-08 · Duas pessoas ao mesmo tempo (concorrência)
1. Abra o portal em **duas janelas**, mesma loja, mesmo produto **indisponível**.
2. Em cada uma, abra a confirmação de **Reativar**.
3. Clique em **Confirmar e executar** nas duas, o mais junto possível.

**Esperado:** nenhuma janela mostra erro; uma mostra "Reativado e confirmado" e a outra "Nada a alterar"; o produto fica em Disponíveis; na auditoria, **um único** PATCH.
**Atenção (limite conhecido, `HOMOLOGACAO_IFOOD.md` 5-E):** a fila vale só **dentro de uma instância** do backend na Vercel. Se as duas requisições caírem em instâncias diferentes, **dois** PATCH podem chegar ao iFood; isso **não** é defeito do teste: as duas telas ainda mostram o estado real lido do iFood. Se acontecer, registre as duas horas de auditoria e leve ao analista (pergunta C-22).
**Evidência:** vídeo com as duas janelas lado a lado + auditoria.

### T-09 · Celular ou janela estreita
1. No celular (ou janela de ~390 px), como administrador, abra **Disponibilidade**.
2. Pesquise, **Pausar** e **Reativar** o produto de teste.

**Esperado:** sem rolagem lateral; cada produto vira um cartão (Categoria, Unidade, Preço, Situação); botão grande e fácil de tocar; resultado fixo no topo; menu navegável.
**Evidência:** 2 prints ou gravação de tela do celular.

### T-10 · Agenda de disponibilidade do produto (C-21)
Use um **produto de teste com adicionais** (de preferência dedicado a este teste). **Atenção:** o portal não limpa agenda (como remover não está documentado); depois do teste deixe o produto com um turno **todos os dias 00:00–23:59** (valor de exemplo da documentação) e escolha horários que **cubram a hora em que você está testando**, para o produto não ficar fora do turno durante o teste.
1. **Antes:** em **Integrações → leitura técnica**, leia o produto (`/flat`) e anote **preço, status, adicionais e agenda atual**. Tire um print.
2. **Cardápio** → loja de teste → localize o produto → coluna **Agenda** → **Editar agenda**. (A tela relê o produto no iFood antes de abrir.)
3. Monte **dois turnos**: Seg a Sex, 11:00–15:00 e Sáb e Dom, 18:00–22:00 (ajuste para cobrir a hora atual) → **Salvar agenda** → leia a confirmação (agenda atual × nova) → **Confirmar e executar**.
4. Abra **Detalhes técnicos** do resultado.
5. **Depois:** repita a leitura técnica do passo 1.
6. Tente criar dois turnos que se sobrepõem no mesmo dia, depois um turno com fim antes do início, depois um turno sem nenhum dia marcado.
7. Salve **a mesma agenda de novo**.
8. Troque para o turno único "Todos os dias, 00:00–23:59" e salve (deixa o produto liberado).
9. Anote o que **você observa** (não é critério): o produto aparece indisponível/em `unsellableItems` fora do turno? O que o `/flat` devolve para o horário (`11:00` ou `11:00:00`)?

**Esperado:**
- Passo 3: cartão verde **"Agenda salva e confirmada"**, tempo de leitura posterior ≤ 2000 ms; a coluna Agenda mostra "2 turnos"; a linha de integridade diz que preço, status e adicionais não mudaram.
- Passo 4: o PATCH é `PATCH /catalog/v2.0/merchants/{merchantId}/items/{itemId}` com corpo **somente** `{"shifts":[…]}` (nada de preço, status ou adicionais).
- Passo 5: **preço, status e adicionais idênticos ao passo 1**; só a agenda mudou, e é a que você enviou.
- Passo 6: a própria tela recusa, junto ao turno, **sem enviar nada** (não aparece requisição na auditoria).
- Passo 7: **"Nada a alterar"** (nenhum PATCH).
- Passo 8: "Agenda salva e confirmada". Se aparecer **"Agenda não confirmada"** (vermelho) ou **"Agenda confirmada, mas outros campos mudaram"**, o resultado é honesto: **não repita**, tire print do cartão e dos detalhes técnicos e leve ao analista.
**Evidência:** vídeo contínuo dos passos 2 a 5 + prints dos passos 1 e 5 + JSON de evidências + anotação do passo 9.

---

## Parte 2 — Vídeos de homologação (V-01 a V-12)

Um vídeo por cenário, com relógio visível. Baixe o JSON de evidências ao fim de cada bloco. Procedimento detalhado: `HOMOLOGACAO_IFOOD.md`, seção 4 (coluna "Procedimento de teste").

| Vídeo | O que gravar | Esperado | Critérios |
|---|---|---|---|
| **V-01** Estado e travas | Homologação → Estado e travas; carregar catálogo; **Diagnosticar leitura do catálogo** | travas verdes; veredito `has_items`/`ok` | C-02, C-03 |
| **V-02** Categorias | Categorias → criar (nome + status) → atualizar nome/ordem/status | cartão de sucesso; a categoria aparece no Cardápio | C-04, C-05 |
| **V-03** Item simples | Itens e adicionais → "Exemplo: produto simples" → Enviar → **Consultar item no iFood** | campos do iFood iguais aos enviados | C-06 |
| **V-04** 2 grupos de adicionais | "Exemplo: com 2 grupos" → Enviar → Consultar | grupos, preços e mín./máx. iguais | C-07 |
| **V-05** Preço | Preço e disponibilidade → item → novo preço → "Alterar preço…" | "Confirmado no iFood em N ms", **N ≤ 2000** | C-09 |
| **V-06** Pausar/reativar e adicional | pela listagem (T-03/T-04/T-06) **e** pelos formulários "Pausar (geral)…", "Reativar (geral)…", "Adicional" | confirmado; produto muda de lista | C-10, C-12 |
| **V-07** Contextos | preços/status distintos por canal (DEFAULT, WHITELABEL, INDOOR) | só os canais **do catálogo** são cobrados; os demais aparecem "fora do catálogo". Se a loja só tem `DEFAULT`, grave assim e **pergunte ao analista** | C-11 |
| **V-08** Idiomas | Idiomas → "Preencher exemplo (3 idiomas)" → categoria → Enviar → consultar | pt-BR, es-CO e en-US com acentos e preços próprios | C-13 |
| **V-09** Lote | Lotes → "Preencher com os itens carregados" → Enviar lote → acompanhar até "concluído" | falhas por produto listadas; mostrar os segundos. **100+ itens em ≤ 10 s exige loja com 100+ produtos** — o portal não cria produtos em massa; combine com o analista o que demonstrar | C-14 |
| **V-10** Erros | Cenários de erro (5) + Validações locais | item inexistente 404, campos ausentes 400, preço inválido 400, JSON inválido 400, código duplicado 409 — cada um com HTTP + código + mensagem em português; validações locais aparecem como "não executado" | C-08, C-15 a C-19 |
| **V-11** Merchant | Gestão da Loja: ver dados/status; criar interrupção; criar outra sobreposta (409); remover; ler e substituir horários | 201, 409 `InterruptionOverlap`, 204; horários substituídos e relidos | M-02 a M-06 |
| **V-12** Agenda do produto | Cardápio → coluna Agenda → Editar agenda (2 turnos) → Salvar → Confirmar; depois **Integrações → leitura técnica** do mesmo produto; repetir a mesma agenda (T-10) | "Agenda salva e confirmada" ≤ 2 s; PATCH só com `shifts`; preço/status/adicionais iguais antes e depois; segunda vez "Nada a alterar". **Datas especiais:** o contrato do `Shift` não tem data — diga isso ao analista (pergunta 6) em vez de gravar | C-21 |

---

## Parte 3 — Fechamento

1. Baixe o JSON final (**Registro e evidências → Baixar evidências**) e, se quiser, carregue a auditoria do servidor.
2. **Desligue as escritas:** remova `IFOOD_WRITES_ENABLED` e `IFOOD_TEST_MERCHANT_ID` do Preview e refaça o deploy.
3. Abra o ticket de homologação no portal do desenvolvedor (Food): anexe os vídeos, o JSON e `HOMOLOGACAO_IFOOD.md`. Resposta em até 5 dias úteis.
4. Leve ao analista as dúvidas da seção 8 do `HOMOLOGACAO_IFOOD.md`: **as 12 perguntas da agenda (seção 8-A; as que mais pesam: 2 (turno que passa da meia-noite), 5 (como limpar a agenda) e 6 (datas especiais))**, a concorrência entre instâncias (texto pronto na seção 5-E), grupos aninhados, idioma como um item por idioma, evidência por teste para 401/429/500, qual endpoint demonstrar como "lote".

**Sobre a agenda (C-21):** ela existe no portal dentro do que o contrato documenta (turnos de horário + dias da semana). **Não** foram implementados, por falta de contrato: datas especiais, turno que atravessa a meia-noite e limpar a agenda. Se o analista exigir algum deles, a resposta dele define o próximo passo.
