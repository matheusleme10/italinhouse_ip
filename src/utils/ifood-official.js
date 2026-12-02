// Cliente e utilitários da integração OFICIAL do iFood (somente leitura). O navegador NUNCA recebe token nem
// credenciais: tudo passa pelas rotas administrativas /api/ifood/official/* (autorizadas no servidor).
const BASE = '/api/ifood/official';

async function get(path) {
  try {
    const response = await fetch(`${BASE}${path}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    return { ok: response.ok, status: response.status, data, retryAfter: Number(response.headers.get('retry-after')) || null };
  } catch {
    return { ok: false, status: 0, data: null, retryAfter: null };
  }
}

const enc = encodeURIComponent;
export const ifoodApi = {
  status: () => get('/status'),
  authCheck: (force = false) => get(`/auth-check${force ? '?force=true' : ''}`),
  merchants: () => get('/merchants'),
  merchant: (id) => get(`/merchants/${enc(id)}`),
  catalogs: (id) => get(`/merchants/${enc(id)}/catalogs`),
  catalog: (id, { catalogId, refresh } = {}) => {
    const params = new URLSearchParams();
    if (catalogId) params.set('catalogId', catalogId);
    if (refresh) params.set('refresh', 'true');
    const query = params.toString();
    return get(`/merchants/${enc(id)}/catalog${query ? `?${query}` : ''}`);
  },
  // Somente leitura: separa "catálogo vazio" de "falha de leitura" e mostra a ESTRUTURA (nunca valores) das respostas do iFood.
  diagnostics: (id, catalogId) => get(`/merchants/${enc(id)}/catalog/diagnostics${catalogId ? `?catalogId=${enc(catalogId)}` : ''}`),
};

// Mensagens em português para cada tipo de falha devolvido pelo servidor (`detail.code`).
const ERROR_TEXT = {
  config: 'As credenciais do iFood não estão configuradas neste ambiente (IFOOD_CLIENT_ID / IFOOD_CLIENT_SECRET).',
  auth: 'O iFood recusou a autenticação do aplicativo.',
  forbidden: 'O aplicativo não tem permissão para este recurso ou loja.',
  not_found: 'Recurso não encontrado no iFood.',
  rate_limited: 'O iFood limitou as requisições. Aguarde um pouco e tente novamente.',
  timeout: 'O iFood demorou demais para responder.',
  network: 'Falha de rede ao falar com o iFood.',
  upstream: 'O iFood está com instabilidade no momento.',
  invalid_response: 'Resposta inesperada do iFood.',
  bad_request: 'Requisição recusada pelo iFood ou identificador inválido.',
  not_allowed: 'Esta loja não está liberada para consulta neste ambiente.',
  validation: 'Os dados enviados foram recusados pelo portal.',
  rejected: 'O iFood recusou os dados enviados.',
  conflict: 'Conflito no iFood (o registro já existe ou se sobrepõe a outro).',
};

// Veredito do diagnóstico de leitura do catálogo (rota /catalog/diagnostics e `snapshot.diagnosis`).
export const DIAGNOSIS = {
  has_items: { tone: 'ok', label: 'Itens lidos com sucesso' },
  ok: { tone: 'ok', label: 'Leitura correta (parâmetro includeItems)' },
  empty_catalog: { tone: 'warn', label: 'Catálogo realmente vazio: o iFood respondeu sem erro e não há itens' },
  no_categories: { tone: 'warn', label: 'O catálogo não possui categorias' },
  read_error: { tone: 'bad', label: 'Falha na leitura dos itens (o catálogo pode não estar vazio)' },
  items_not_embedded: { tone: 'warn', label: 'O iFood não embutiu os itens nas categorias; a leitura por categoria os encontrou' },
  legacy_param_only: { tone: 'warn', label: 'Só o parâmetro antigo (deprecated) devolveu itens' },
  products_without_items: { tone: 'warn', label: 'Há produtos cadastrados, mas nenhum item vendável associado a categorias' },
};

export function describeError(result, fallback = 'Não foi possível consultar a API do iFood.') {
  if (!result) return fallback;
  if (result.status === 401) return 'Sua sessão expirou. Entre novamente.';
  if (result.status === 403 && !result.data?.detail?.code) return 'Apenas administradores podem consultar a API do iFood.';
  if (result.status === 0) return 'Sem conexão com o portal.';
  const detail = result.data?.detail;
  if (detail && typeof detail === 'object') {
    const base = ERROR_TEXT[detail.code] || detail.message || fallback;
    const extra = detail.code === 'rate_limited' && (detail.retryAfter || result.retryAfter) ? ` Tente em ~${Math.ceil(detail.retryAfter || result.retryAfter)}s.` : '';
    const upstream = detail.upstreamStatus ? ` (HTTP ${detail.upstreamStatus} do iFood)` : '';
    // Mensagem original do iFood, já saneada pelo servidor, ajuda a diagnosticar (ex.: módulo não habilitado).
    const raw = detail.message && detail.message !== base && detail.code !== 'config' ? ` Detalhe: ${detail.message}` : '';
    return `${base}${upstream}${extra}${raw}`;
  }
  if (typeof detail === 'string') return detail;
  return fallback;
}

export const AVAILABILITY = {
  available: { label: 'Disponível', tone: 'ok', hint: 'Item vendável.' },
  manual_pause: { label: 'Pausa manual', tone: 'manual', hint: 'Alguém pausou o item, a categoria, o grupo ou o complemento. Reativável.' },
  temporary: { label: 'Indisponibilidade temporária', tone: 'temporary', hint: 'Falta de estoque ou interrupção da loja: volta quando a condição passa.' },
  restriction: { label: 'Outras restrições', tone: 'restriction', hint: 'Problema de cadastro ou regra (violação, preço ausente, grupo sem opção…).' },
};

export const AVAILABILITY_ORDER = ['manual_pause', 'temporary', 'restriction', 'available'];
export const SCOPE_LABEL = { item: 'Item', category: 'Categoria', option_group: 'Grupo de complementos', option: 'Complemento', store: 'Loja' };

export function formatPrice(value) {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' }) : '—';
}

export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours} h ${String(minutes).padStart(2, '0')} min` : `${minutes} min`;
}

// Motivos agregados exatamente como o iFood devolveu (código original preservado; `known=false` = não catalogado).
export function summarizeReasons(items = []) {
  const map = new Map();
  for (const item of items) {
    for (const reason of item.reasons || []) {
      const entry = map.get(reason.code) || { code: reason.code, label: reason.label, kind: reason.kind, scope: reason.scope, known: reason.known !== false, count: 0 };
      entry.count += 1;
      map.set(reason.code, entry);
    }
  }
  return [...map.values()].sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));
}

export function countByAvailability(items = []) {
  const counts = { available: 0, manual_pause: 0, temporary: 0, restriction: 0 };
  for (const item of items) counts[item.availability] = (counts[item.availability] || 0) + 1;
  return counts;
}

const norm = (value) => String(value ?? '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();

export function filterItems(items = [], { kind = 'unavailable', query = '' } = {}) {
  const q = norm(query).trim();
  return items.filter((item) => {
    if (kind === 'unavailable' && item.availability === 'available') return false;
    if (kind !== 'all' && kind !== 'unavailable' && item.availability !== kind) return false;
    if (!q) return true;
    const haystack = [item.name, item.productId, item.categoryName, item.externalCode, ...(item.reasons || []).map((r) => `${r.code} ${r.label}`)];
    return haystack.some((part) => norm(part).includes(q));
  });
}

export function reasonsSourceLabel(snapshot) {
  const sources = new Set((snapshot?.items || []).filter((i) => i.availability !== 'available').map((i) => i.reasonsSource));
  if (sources.has('derived')) return 'Motivos deduzidos dos status (a lista oficial de itens não vendáveis não foi retornada).';
  if (sources.has('ifood')) return 'Motivos conforme a lista oficial de itens não vendáveis do iFood.';
  return '';
}
