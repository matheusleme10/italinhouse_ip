import { AVAILABILITY_ORDER, countByAvailability, filterItems, isAvailable, summarizeReasons } from './ifood-official.js';
import { channelLabel } from './ifood-availability.js';

// Visões operacionais da listagem do iFood (Cardápio e Disponibilidade). Funções puras sobre o snapshot do catálogo: contagens,
// filtros e a listagem usam o MESMO predicado (`availability` decidido no servidor), então números e linhas nunca divergem.

export const VIEWS = [['unavailable', 'Indisponíveis'], ['available', 'Disponíveis'], ['all', 'Todos']];
export const KIND_CHOICES = AVAILABILITY_ORDER.filter((kind) => kind !== 'available');

export const categoryKey = (item) => String(item?.categoryId || item?.categoryName || '');

// Categorias na ordem do iFood (campo `index`), seguidas das que só aparecem nos itens. `count` = itens da categoria.
export function categoryChoices(snapshot) {
  const items = snapshot?.items || [];
  const counts = new Map();
  for (const item of items) counts.set(categoryKey(item), (counts.get(categoryKey(item)) || 0) + 1);
  const listed = [...(snapshot?.categories || [])].filter((c) => c && (c.id || c.name))
    .sort((a, b) => (Number(a.index) || 0) - (Number(b.index) || 0));
  const out = [];
  const seen = new Set();
  for (const c of listed) {
    const key = String(c.id || c.name);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ id: key, name: c.name || 'Sem nome', status: c.status || null, count: counts.get(key) || 0 });
  }
  for (const item of items) {
    const key = categoryKey(item);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ id: key, name: item.categoryName || 'Sem categoria', status: item.categoryStatus || null, count: counts.get(key) || 0 });
  }
  return out;
}

// Recorte comum a contagens e listagem: categoria + pesquisa. A situação (view/kind/reason) é aplicada depois.
export function scopeItems(items = [], { category = '', query = '' } = {}) {
  const inCategory = category ? items.filter((item) => categoryKey(item) === category) : items;
  return filterItems(inCategory, { kind: 'all', query });
}

// Produto com pelo menos um adicional indisponível (o próprio produto pode estar disponível: por isso há um filtro à parte).
export const hasOptionDown = (item) => unavailableOptionCount(item) > 0;

export function viewCounts(items = [], scope = {}) {
  const scoped = scopeItems(items, scope);
  const available = scoped.filter(isAvailable).length;
  return { all: scoped.length, available, unavailable: scoped.length - available, byKind: countByAvailability(scoped), optionsDown: scoped.filter(hasOptionDown).length };
}

// Motivo "sintetizado" pelo portal (status UNAVAILABLE sem código do iFood) vira uma frase curta para o operador.
export const NO_REASON_LABEL = 'Motivo não informado pelo iFood';
const reasonLabel = (reason) => (reason.source === 'status' ? NO_REASON_LABEL : reason.label);

export function reasonChoices(items = [], scope = {}) {
  return summarizeReasons(scopeItems(items, scope).filter((item) => !isAvailable(item)))
    .map((r) => ({ code: r.code, label: reasonLabel(r), count: r.count }));
}

// `view`: indisponíveis (tudo que não está disponível, inclusive não verificados) | disponíveis | todos. `kind` e `reason` refinam;
// `options: 'unavailable'` mantém só os produtos com adicional indisponível (em qualquer situação do produto).
export function listItems(items = [], { view = 'unavailable', category = '', kind = '', reason = '', query = '', options = '' } = {}) {
  const base = filterItems(scopeItems(items, { category }), { kind: view, query });
  return base.filter((item) => (!kind || item.availability === kind) && (!reason || (item.reasons || []).some((r) => r.code === reason))
    && (options !== 'unavailable' || hasOptionDown(item)));
}

// Itens por categoria, na ordem do cardápio (categorias sem itens aparecem vazias para o operador enxergar o cadastro completo).
export function groupByCategory(items = [], snapshot = null, { category = '', query = '', view = 'all' } = {}) {
  const shown = listItems(items, { view, category, query });
  const byKey = new Map();
  for (const item of shown) {
    const key = categoryKey(item);
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(item);
  }
  const order = categoryChoices(snapshot || { items });
  const groups = order.filter((c) => (!category || c.id === category)).map((c) => ({ ...c, items: byKey.get(c.id) || [], total: c.count }));
  const filtered = Boolean(query) || view !== 'all';
  return filtered ? groups.filter((g) => g.items.length) : groups;
}

// Texto do canal de um catálogo para o operador (o UUID do catálogo fica nos detalhes técnicos).
export function catalogLabel(catalog) {
  const contexts = [].concat(catalog?.context || catalog?.catalogContext || []).filter(Boolean);
  return contexts.length ? contexts.map(channelLabel).join(' + ') : 'Catálogo';
}

// Nome da unidade para exibição; só desambigua com o final do ID quando duas lojas têm o mesmo nome.
export function merchantOptions(merchants = []) {
  const names = new Map();
  for (const m of merchants) names.set(m.name, (names.get(m.name) || 0) + 1);
  return merchants.map((m) => ({ id: m.id, label: names.get(m.name) > 1 ? `${m.name} (…${String(m.id).slice(-4)})` : (m.name || 'Loja sem nome') }));
}

export function unavailableOptionCount(item) {
  return (item?.optionGroups || []).reduce((sum, group) => sum + (group.options || []).filter((o) => o.available === false).length, 0);
}

// Motivos com código do iFood, sem repetir. O motivo "sintetizado" (source: status) fica de fora: a situação já diz "motivo não informado".
export function uniqueReasonLabels(item) {
  const seen = new Set();
  const labels = [];
  for (const reason of item?.reasons || []) {
    if (reason.source === 'status') continue;
    const label = reason.label || reason.code;
    if (!label || seen.has(label)) continue;
    seen.add(label);
    labels.push(label);
  }
  return labels;
}
