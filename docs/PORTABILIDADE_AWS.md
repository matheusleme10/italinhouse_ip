# Portabilidade e migração Vercel → AWS

**Situação:** a aplicação roda na Vercel e será migrada para a AWS no futuro. **Nada da AWS foi implementado.**
Este documento registra (1) as diretrizes de arquitetura, (2) o que já foi preparado, (3) cada dependência da
Vercel que será substituída e (4) o roteiro de migração. Atualize-o sempre que surgir uma nova dependência.

## 1. Diretrizes

1. Frontend React e backend FastAPI independentes da hospedagem.
2. **Todo acesso a objetos (hoje, Vercel Blob) passa por `backend/storage.py`** (contrato `ObjectStorage`).
3. Regras de negócio, autenticação, integração iFood e acesso ao PostgreSQL **não** usam recursos exclusivos da Vercel.
4. Configuração e credenciais **somente por variáveis de ambiente** (nunca no código ou em arquivos versionados).
5. Sem infraestrutura AWS agora e sem grandes refatorações: só portabilidade nas implementações atuais.

## 2. O que já está preparado

| Peça | Arquivo | Função |
|---|---|---|
| Contrato e adaptador de objetos | `backend/storage.py` | `ObjectStorage` (`get`, `get_many`, `put`, `delete`, `list_paths`), `VercelBlobStorage`, seleção por `STORAGE_BACKEND` (padrão `vercel_blob`; outro valor falha com `StorageConfigError`) |
| Ambiente de hospedagem | `backend/hosting.py` | Único módulo que lê variáveis da plataforma (`VERCEL`, `AWS_LAMBDA_FUNCTION_NAME`): disco efêmero e cookies `Secure` |
| Portas do login individual | `backend/auth_v2/ports.py`, `state.py` | `UserRepository`, `UnitRepository`, `SecurityStore`, `EventSink`, `StateBackend` — o `BlobBackend` é o adaptador do estado de segurança |
| Testes-guarda | `tests/test_storage_layer.py` | Falham se o SDK da Vercel for importado fora dos dois adaptadores ou se `VERCEL*`/`AWS_LAMBDA*` forem lidas fora de `hosting.py` |

**Mudança feita nesta etapa (refatoração mecânica):** os 21 pontos de `backend/main.py` que chamavam o SDK do
Vercel Blob passaram a usar `ObjectStorage`; `main.py` não importa mais nenhum SDK da Vercel. O comportamento foi
comparado antes/depois com um SDK simulado (59 cenários: resultados, chamadas ao SDK com argumentos e estado final
**idênticos**). Diferenças deliberadas e sem efeito funcional: (a) na leitura do log de acesso, um objeto removido
entre "listar" e "ler" agora é ignorado em vez de gerar erro; (b) alguns fluxos abrem 2 conexões ao SDK (listar +
ler) em vez de 1. Para desfazer: `git revert` do commit de portabilidade.

### Isolamento por estágio (Preview x Produção)

O recurso de cada estágio é escolhido pelo **estágio do deploy** (`hosting.deployment_stage()`: `VERCEL_ENV` na
Vercel, `APP_ENV` fora dela), **sem fallback entre estágios**:

| Estágio | Token do Blob usado | Se faltar |
|---|---|---|
| `preview` | **somente** `BLOB_PREVIEW_READ_WRITE_TOKEN` (confere com `BLOB_PREVIEW_STORE_ID`; recusa se apontar para o mesmo store de um token de produção) | Armazenamento indisponível; login individual nega (nunca outro store, nunca disco efêmero) |
| `production`, `development`, desconhecido | `BLOB_READ_WRITE_TOKEN` ou, como antes, a 1ª `*_READ_WRITE_TOKEN` da integração — **nunca** o token do Preview | Como antes (produção: indisponível; local: disco) |

Garantias adicionais: o adaptador **recusa token vazio ou `None`** (o SDK, sem token explícito, procuraria
`BLOB_READ_WRITE_TOKEN` no ambiente); `VERCEL_ENV` vence `APP_ENV` (um `APP_ENV=production` esquecido em "All
Environments" não vira produção no Preview); o login individual usa a mesma resolução e, sem token em ambiente
efêmero, usa `UnavailableBackend` (falha fechada). `/api/health` mostra `deploymentStage` e `blobTokenSource` (só o
**nome** da variável ou o motivo da recusa; nunca o token). O script `scripts/validar_blob_preview.py` valida a
gravação e a leitura **privadas** com o token real do Preview. Teste: `tests/test_blob_environment_isolation.py`.

## 3. Dependências específicas da Vercel (o que será substituído)

| # | Dependência | Onde está | Equivalente na AWS | Esforço |
|---|---|---|---|---|
| 1 | **Vercel Blob (assíncrono)** | `backend/storage.py::VercelBlobStorage`; pacote `vercel==0.7.1` em `requirements.txt` | Bucket S3 **privado**; nova classe `S3Storage` (boto3/aioboto3) registrada em `_PROVIDERS`; as chaves (`ital-dashboard/...`) permanecem iguais | Baixo (1 classe) + cópia dos dados |
| 2 | **Vercel Blob (síncrono)** — estado de segurança do login | `backend/auth_v2/state.py::BlobBackend` | `S3StateBackend` (porta `StateBackend`: `read`/`write` de JSON) ou DynamoDB | Baixo |
| 3 | Gate "armazenamento configurado" = `if BLOB_TOKEN:` (31 linhas em `main.py`), `/api/health` (`blobConfigured`, `blobTokenSource`, `storageMode: "vercel-blob"`) e testes que fazem `BLOB_TOKEN=""` | `backend/main.py`, `tests/` | Trocar por `storage.is_configured()` (ex.: bucket definido) | Baixo (mecânico) |
| 4 | Credencial `BLOB_READ_WRITE_TOKEN` / `*_READ_WRITE_TOKEN` (produção) e `BLOB_PREVIEW_READ_WRITE_TOKEN` / `BLOB_PREVIEW_STORE_ID` (Preview) | `storage.resolve_blob_token()` (por estágio) | Papel IAM da tarefa/função (sem token); um bucket por estágio escolhido por `APP_ENV`. O resolvedor só serve ao provedor `vercel_blob` | Nenhum (some) |
| 5 | Textos e evento de log que citam "Vercel Blob" (erros 503 e `"event": "vercel_blob_error"`) | `main.py` (`_report_blob_error`, mensagens de `CloudStorageError`) | Texto neutro; **avisar quem tem alerta/painel filtrando `vercel_blob_error`** | Baixo |
| 6 | Entrada serverless | `api/index.py` (`from backend.main import app`) | ASGI padrão: `uvicorn backend.main:app` em contêiner (ECS Fargate / App Runner) ou Lambda + Mangum | Baixo–médio |
| 7 | Roteamento | `vercel.json` (rewrites `/api/*` → função; demais → `index.html`) e `tests/test_vercel_routes.py` | CloudFront: comportamento `/api/*` → origem da API (ALB/API Gateway); padrão → S3 com SPA fallback. Trocar o teste por um equivalente da nova configuração | Médio |
| 8 | Build/publicação do frontend | Build automático da Vercel (`npm run build` → `dist/`); `@vercel/blob` em `package.json` **sem uso** em `src/` | GitHub Actions: build → S3 → invalidação do CloudFront. Remover `@vercel/blob` (pode sair já, independe da migração) | Médio |
| 9 | Variáveis da plataforma | `backend/hosting.py` (`VERCEL`, `VERCEL_ENV`) | `AWS_LAMBDA_FUNCTION_NAME` já é reconhecida; em ECS defina `APP_EPHEMERAL_FS=1`, `NODE_ENV=production` (ou `APP_COOKIE_SECURE=1`) e **`APP_ENV=production|preview`** em cada ambiente | Configuração |
| 10 | Ambientes e proteção | Production/Preview por branch, escopo de variáveis, Deployment Protection (Vercel Authentication) | SSM Parameter Store / Secrets Manager por ambiente; ambiente de staging com bucket próprio; proteção por Cognito/OIDC no ALB, WAF ou lista de IPs | Médio |
| 11 | **IP do cliente** = 1º valor de `X-Forwarded-For` | `main.py` (2 pontos), `auth_v2/http.py` (1 ponto; usado no bloqueio por IP) | Na Vercel o cabeçalho é definido pela plataforma; em **ALB/CloudFront o IP real é acrescentado ao final** e o 1º valor pode ser forjado (burla o bloqueio por IP e falsifica o log). Unificar numa função e ler pela direita conforme o nº de proxies confiáveis (variável, ex.: `TRUSTED_PROXY_HOPS`) | **Alto — fazer na migração** |
| 12 | Limites de função | Constantes "limite seguro de 4 MB" (HTTP 413) em `main.py`; tempo máximo (`IFOOD_TOTAL_BUDGET`: 25 s padrão, 8 s se o limite for 10 s) | Lambda síncrona ≈ 6 MB, API Gateway 10 MB, ECS/ALB sem limite prático: ajustar por variável. A divisão em chunks mensais continua válida | Baixo |
| 13 | Conexões PostgreSQL por requisição (`psycopg2`) | `auth_v2/repository_pg.py`, `scripts/` | Lambda: RDS Proxy; ECS: pool. Banco na mesma VPC e SSL | Médio |
| 14 | Agendamentos | `CRON_SECRET` + cron-job.org (externo) e `schedule:` do GitHub Actions — **não usa Vercel Cron** | Portável; opcional: EventBridge Scheduler chamando o mesmo endpoint com o mesmo Bearer | Opcional |

### Pontos de atenção (não são dependências, mas mudam de comportamento)

- **Mesmo domínio para frontend e API.** O login usa cookies (`__Host-` no login individual: exigem HTTPS,
  `Path=/` e nenhum `Domain`) e CSRF. Sirva `/` e `/api/*` pelo **mesmo host** (CloudFront). Domínios separados
  exigem reavaliar cookies e CORS.
- **Cookies `Secure`.** Sem a variável `VERCEL`, só `NODE_ENV=production` ou `APP_COOKIE_SECURE=1` mantêm o atributo.
- **Estado em memória** (caches de 60–300 s, runtime do login, token do iFood em cache) é por instância, como já é
  hoje com várias instâncias na Vercel.
- **Estado de segurança em objetos** (bloqueios, revogação): leitura-modificação-escrita sem atomicidade (limitação
  já documentada). O S3 é consistente na leitura após escrita e aceita escrita condicional (`If-Match`), o que
  permite fechar a corrida; a alternativa é DynamoDB ou colunas no PostgreSQL.
- **Blob de Preview separado** hoje equivale a um bucket (ou prefixo) próprio por ambiente na AWS.

## 4. O que já é independente da hospedagem (verificado)

- **Frontend (`src/`):** nenhuma referência à Vercel; chama `/api/...` com caminho relativo (em desenvolvimento, proxy do Vite).
- **API:** `backend.main:app` é ASGI padrão e roda com `uvicorn` em qualquer lugar.
- **PostgreSQL:** `psycopg2` + variáveis `DB_*` / `AUTH_V2_*`, qualquer servidor com SSL.
- **iFood:** `httpx` + variáveis `IFOOD_*` (somente leitura).
- **Login individual:** regras atrás de portas (`ports.py`); só o adaptador do estado conhece o Blob.
- **Automação:** workflows do GitHub Actions; a única ligação com a hospedagem é o secret `DASHBOARD_PUBLIC_URL`.

## 5. Variáveis de ambiente

| Grupo | Variáveis | Observação |
|---|---|---|
| Neutras (valem em qualquer hospedagem) | `ADMIN_PASSWORD_HASH`, `FRANCHISE_PASSWORD_HASH`, `FRANCHISE_POTENTIAL_PASSWORD_HASH`, `SESSION_SECRET`, `IFOOD_*`, `AUTH_V2_*`, `DB_*`, `SMTP_*`, `WHATSAPP_*`, `NOTIFY_EMAIL_TO`, `AUTO_NOTIFY_ON_UPLOAD`, `GITHUB_SYNC_*`, `CRON_SECRET`, `DASHBOARD_PUBLIC_URL`, `DASHBOARD_SERVICE_TOKEN`, `CORS_ORIGINS`, `LOG_LEVEL`, `NODE_ENV` | Em produção: Secrets Manager / SSM |
| Específicas da Vercel (somem na migração) | `BLOB_READ_WRITE_TOKEN` (e `*_READ_WRITE_TOKEN`) — **só Production**; `BLOB_PREVIEW_READ_WRITE_TOKEN`, `BLOB_PREVIEW_STORE_ID`, `BLOB_PREVIEW_WEBHOOK_PUBLIC_KEY` — **só Preview** (a última não é usada); `VERCEL`, `VERCEL_ENV` (definidas pela plataforma) | Só o provedor `vercel_blob` usa os tokens |
| Novas e opcionais | `STORAGE_BACKEND` (padrão `vercel_blob`), `APP_ENV` (fora da Vercel), `APP_COOKIE_SECURE`, `APP_EPHEMERAL_FS` | **Nenhuma precisa ser criada na Vercel agora** |

## 6. Roteiro de migração (referência — não executar sem decisão)

1. Criar bucket S3 privado **por ambiente** (produção e preview/staging; bloqueio de acesso público, criptografia,
   versionamento) e papel IAM mínimo por ambiente (Get/Put/Delete/List nos prefixos `ital-dashboard/`). O ambiente
   é escolhido por `APP_ENV`, com as mesmas regras de isolamento do Blob (sem fallback entre estágios).
2. Implementar `S3Storage` (contrato `ObjectStorage`) e `S3StateBackend` (porta `StateBackend`); registrar e
   selecionar com `STORAGE_BACKEND=s3`. Reaproveitar `tests/test_storage_layer.py` como teste de contrato.
3. Substituir o gate `BLOB_TOKEN` por `storage.is_configured()` e neutralizar textos/evento de log (itens 3 e 5).
4. Corrigir o IP do cliente (item 11) e ajustar limites (item 12).
5. Hospedar a API (ECS Fargate/App Runner, ou Lambda + Mangum) e o frontend (S3 + CloudFront, mesmo domínio).
6. Segredos em Secrets Manager/SSM; ambiente de staging separado.
7. Pipelines no GitHub Actions; atualizar `DASHBOARD_PUBLIC_URL` e as chamadas externas (cron-job.org).
8. Copiar os objetos do Blob para o S3 mantendo as chaves; ensaiar em staging; cortar por DNS; manter a Vercel
   como retorno por alguns dias.

## 7. Regras para novas implementações

- Não importar `vercel` nem `@vercel/*` fora dos dois adaptadores (teste-guarda).
- Não ler `VERCEL*` nem `AWS_LAMBDA*` fora de `backend/hosting.py` (teste-guarda).
- Objetos sempre via `ObjectStorage`; nunca URLs públicas do Blob.
- Recurso por estágio (armazenamento, banco, filas) é escolhido pelo estágio e **nunca cai no recurso de outro
  estágio**; faltando a credencial, a funcionalidade fica indisponível (falha fechada) e o teste de isolamento cobre.
- Nunca criar cliente de SDK sem credencial explícita (o SDK procura a credencial no ambiente).
- Sem hostnames fixos: URLs absolutas por variável (`AUTH_V2_PUBLIC_URL`, `DASHBOARD_PUBLIC_URL`).
- Não adotar recursos exclusivos da Vercel (Edge/Routing Middleware, ISR, KV, Cron, Analytics, Speed Insights).
  Hoje nenhum é usado. Existe no remoto uma branch criada pela Vercel (`vercel/install-vercel-speed-insights-*`)
  que **não foi mesclada na `main`**; mesclá-la adicionaria uma dependência exclusiva da Vercel.
- Nova rota `/api/...`: incluir no `vercel.json` **e** neste inventário (a regra do item 7 muda na migração).
