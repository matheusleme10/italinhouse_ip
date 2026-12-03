import { tabEnabled } from '../config/features.js';

// Agrupamento do menu lateral. Só organiza: cada aba continua com o mesmo id, rota e página. Uma aba que não esteja em nenhum grupo cai em
// "Outros" (nada some silenciosamente) e abas desligadas por configuração (features.js) saem do menu sem apagar dados.
export const ADMIN_NAV_GROUPS = Object.freeze([
  { id: 'overview', label: 'Visão geral', tabs: ['network'] },
  { id: 'monitoring', label: 'Monitoramento', tabs: ['cats', 'items', 'rank', 'revenue', 'alerts', 'notify', 'franch', 'forneria'] },
  { id: 'ifood', label: 'Gestão iFood (API)', tabs: ['ifood-menu', 'ifood-avail', 'ifood-store'] },
  { id: 'admin', label: 'Administração', tabs: ['update', 'access', 'users', 'ifood-integ', 'ifood-homolog'] },
]);

export function navGroups({ tabs, role, features } = {}) {
  const available = (tabs || []).filter((tab) => tabEnabled(tab.id, features));
  if (role !== 'admin') return [{ id: 'main', label: '', tabs: available }];
  const byId = new Map(available.map((tab) => [tab.id, tab]));
  const used = new Set();
  const groups = ADMIN_NAV_GROUPS.map((group) => ({
    id: group.id, label: group.label,
    tabs: group.tabs.filter((id) => byId.has(id) && !used.has(id)).map((id) => { used.add(id); return byId.get(id); }),
  })).filter((group) => group.tabs.length);
  const rest = available.filter((tab) => !used.has(tab.id));
  if (rest.length) groups.push({ id: 'other', label: 'Outros', tabs: rest });
  return groups;
}

export const groupOfTab = (tabId, groups) => groups.find((group) => group.tabs.some((tab) => tab.id === tabId))?.id || '';
