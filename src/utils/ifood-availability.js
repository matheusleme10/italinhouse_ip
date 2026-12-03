// Pausar e reativar pela listagem (um clique): o operador escolhe o canal e confirma; o SERVIDOR monta o PATCH a partir do estado
// real do item, relê o iFood e devolve um desfecho claro. Aqui ficam só as regras de apresentação (sem UUID, sem payload na tela).
import { describeWriteError, homologationApi, makeLogEntry } from './ifood-homologation.js';
import { isAvailable } from './ifood-official.js';

export const ACTION_LABEL = { pause: 'Pausar', reactivate: 'Reativar' };
export const ACTION_DONE = { pause: 'Pausado', reactivate: 'Reativado' };

// O desfecho nunca é "sucesso" só porque o iFood respondeu 200: só `confirmed`/`unchanged` são sucesso.
export const OUTCOME = {
  confirmed: { label: 'Confirmado no iFood', tone: 'ok', ok: true },
  unchanged: { label: 'Nada a alterar', tone: 'ok', ok: true },
  blocked: { label: 'Continua indisponível', tone: 'warn', ok: false },
  not_confirmed: { label: 'Não confirmado pelo iFood', tone: 'bad', ok: false },
  unverified: { label: 'Resultado não verificado', tone: 'warn', ok: false },
};

const CONTEXT_LABEL = { DEFAULT: 'Delivery', WHITELABEL: 'Cardápio digital', INDOOR: 'Salão' };
export const channelLabel = (context) => (CONTEXT_LABEL[context] ? `${CONTEXT_LABEL[context]} (${context})` : String(context));

// Item disponível -> "Pausar"; qualquer outro estado -> "Reativar" (se o item segue bloqueado por categoria/restrição, o resultado diz o porquê).
export const actionFor = (entry) => (isAvailable(entry) || entry?.available === true ? 'pause' : 'reactivate');

// Complemento: `available` true/false; null = sem status na leitura (não dá para afirmar nada: sem botão).
export const canActOnOption = (option) => option?.available === true || option?.available === false;

// Canais do catálogo carregado (`snapshot.catalog.context`). Só há o que escolher quando existe mais de um.
export function catalogChannels(snapshot) {
  const raw = snapshot?.catalog?.context;
  const list = [].concat(raw || []).map((c) => String(c).toUpperCase()).filter(Boolean);
  return [...new Set(list)];
}

export function scopeChoices(snapshot) {
  const channels = catalogChannels(snapshot);
  if (channels.length < 2) return [];
  return [{ id: 'all', label: 'Todos os canais' }, ...channels.map((id) => ({ id, label: channelLabel(id) }))];
}

export const scopeText = (scope, snapshot) => {
  const channels = catalogChannels(snapshot);
  if (scope && scope !== 'all') return channelLabel(scope);
  return channels.length === 1 ? channelLabel(channels[0]) : 'Todos os canais';
};

// Corpo do pedido: só a intenção (ação e canal). O PATCH é montado no servidor.
export function changeRequest({ action, scope = 'all', itemId, catalogId }) {
  const body = { action, scope: scope || 'all' };
  if (itemId) body.itemId = itemId;
  if (catalogId) body.catalogId = catalogId;
  return body;
}

export function targetFromItem(item, { action, scope } = {}) {
  return { kind: 'item', id: item.id, itemId: item.id, name: item.name || `Produto ${item.productId || ''}`.trim(), category: item.categoryName,
    current: item, action: action || actionFor(item), scope: scope || 'all' };
}

export function targetFromOption(item, group, option, { action, scope } = {}) {
  return { kind: 'option', id: option.id, itemId: item.id, name: option.name || `Produto ${option.productId || ''}`.trim(),
    category: `${item.name || 'Item'} › ${group?.name || 'Grupo'}`, current: option, action: action || actionFor(option), scope: scope || 'all' };
}

export const targetKey = (target) => `${target.kind}:${target.id}`;

export async function changeAvailability(merchantId, target, catalogId) {
  return homologationApi.changeAvailability(merchantId, target.kind, target.id,
    changeRequest({ action: target.action, scope: target.scope, itemId: target.kind === 'option' ? target.itemId : undefined, catalogId }));
}

// Resultado da chamada -> o que a tela mostra. `result` = { ok, status, data } do cliente HTTP.
export function interpret(result, target) {
  if (!result?.ok) {
    return { ok: false, outcome: 'error', tone: 'bad', title: 'Operação não realizada', message: describeWriteError(result), remaining: [],
      propagation: null, technical: result?.data?.detail?.operation ? { operation: result.data.detail.operation } : null };
  }
  const data = result.data || {};
  const meta = OUTCOME[data.outcome] || OUTCOME.unverified;
  const title = data.outcome === 'confirmed' ? `${ACTION_DONE[target?.action || data.action] || 'Alterado'} e confirmado` : meta.label;
  return { ok: Boolean(data.ok), outcome: data.outcome, tone: data.tone || meta.tone, title, message: data.message || '',
    remaining: data.remaining || [], propagation: data.propagation || null, before: data.before || null, after: data.after || null,
    scopeContexts: data.scopeContexts || [], technical: data.technical || null, name: data.name || target?.name || null };
}

// Mesma estrutura do registro de homologação (evidências): o servidor devolve `operation`/`verification` dentro de `technical`.
export function toLogEntry(target, result, now = new Date()) {
  const data = result?.data || {};
  const technical = data.technical || {};
  const shaped = result?.ok ? { ...result, data: { operation: technical.operation, verification: technical.verification, message: data.message, outcome: data.outcome } } : result;
  const entry = makeLogEntry({ title: `${ACTION_LABEL[target.action]} ${target.kind === 'item' ? 'item' : 'adicional'} «${target.name}» (${scopeText(target.scope, null)})`,
    result: shaped, preview: technical.sent ?? changeRequest({ action: target.action, scope: target.scope }), now });
  if (result?.ok) {
    entry.ok = Boolean(data.ok);                                         // pedido aceito pelo iFood != item no estado pedido
    entry.kind = data.outcome || entry.kind;
    entry.message = data.message || entry.message;
    entry.response = { outcome: data.outcome, message: data.message, remaining: data.remaining, propagation: data.propagation, before: data.before, after: data.after };
  }
  return entry;
}
