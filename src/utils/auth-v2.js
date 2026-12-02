// Cliente do login individual (v2). O servidor decide TUDO (sessão, unidades, permissões); aqui só chamamos a API.
// O token CSRF devolvido no login fica só em memória e é anexado a toda escrita same-origin.
let csrfToken = null;
let guardInstalled = false;
const SAFE = new Set(['GET', 'HEAD', 'OPTIONS']);

export function setCsrfToken(token) {
  csrfToken = token || null;
  if (csrfToken && !guardInstalled && typeof window !== 'undefined' && typeof window.fetch === 'function') {
    guardInstalled = true;
    const original = window.fetch.bind(window);
    window.fetch = (input, init = {}) => {
      const method = String(init.method || 'GET').toUpperCase();
      const url = typeof input === 'string' ? input : (input?.url || '');
      const sameOrigin = url.startsWith('/') || url.startsWith(window.location.origin);
      if (csrfToken && sameOrigin && !SAFE.has(method)) {
        const headers = new Headers(init.headers || {});
        if (!headers.has('X-CSRF-Token')) headers.set('X-CSRF-Token', csrfToken);
        return original(input, { ...init, headers });
      }
      return original(input, init);
    };
  }
}

export function clearCsrfToken() {
  csrfToken = null;
}

async function call(path, { method = 'GET', body } = {}) {
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    cache: 'no-store',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  if ((response.headers.get('content-type') || '').includes('json')) {
    data = await response.json().catch(() => null);
  }
  return { ok: response.ok, status: response.status, data, action: response.headers.get('x-auth-action'), blocked: response.headers.get('x-auth-blocked') };
}

// Mensagens seguras: nunca revelam se o usuário existe.
export function friendlyError(result, fallback = 'Não foi possível concluir. Tente novamente.') {
  if (!result) return fallback;
  if (result.status === 401) return 'Usuário ou senha inválidos.';
  if (result.status === 429) return 'Muitas tentativas. Aguarde alguns minutos e tente novamente.';
  if (result.blocked === 'db-writes-disabled') return 'A gravação ainda não foi liberada pelo responsável pelo banco de dados.';
  if (result.blocked === 'schema') return 'Este recurso depende de uma estrutura de banco que ainda não foi aprovada.';
  if (result.status === 503) return 'Serviço de autenticação temporariamente indisponível.';
  if (result.status === 403) return 'Você não tem permissão para esta ação.';
  const detail = result.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail?.message) return detail.message;
  return fallback;
}

export async function fetchAuthConfig() {
  try {
    const response = await fetch('/api/v2/auth/config', { credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok || !(response.headers.get('content-type') || '').includes('json')) return { enabled: false };
    const data = await response.json();
    return { enabled: Boolean(data?.enabled), legacyLogin: data?.legacyLogin !== false };
  } catch {
    return { enabled: false };
  }
}

export async function loginV2(identifier, password) {
  const result = await call('/api/v2/auth/login', { method: 'POST', body: { identifier, password } });
  if (result.ok) setCsrfToken(result.data?.csrfToken);
  return result;
}

export const fetchMe = () => call('/api/v2/me');
export const changePassword = (currentPassword, newPassword) => call('/api/v2/auth/change-password', { method: 'POST', body: { currentPassword, newPassword } });
export const requestPasswordReset = (identifier) => call('/api/v2/auth/forgot', { method: 'POST', body: { identifier } });
export const checkResetToken = (token) => call(`/api/v2/auth/reset/check?token=${encodeURIComponent(token)}`);
export const confirmPasswordReset = (token, newPassword) => call('/api/v2/auth/reset', { method: 'POST', body: { token, newPassword } });
export const selectUnit = (unitId) => call('/api/v2/unit/select', { method: 'POST', body: { unitId } });

export async function logoutV2() {
  const result = await call('/api/v2/auth/logout', { method: 'POST' });
  clearCsrfToken();
  return result;
}

export const adminApi = {
  overview: () => call('/api/v2/admin/users'),
  create: (body) => call('/api/v2/admin/users', { method: 'POST', body }),
  update: (id, body) => call(`/api/v2/admin/users/${id}`, { method: 'PATCH', body }),
  setUnits: (id, unitIds) => call(`/api/v2/admin/users/${id}/units`, { method: 'PUT', body: { unitIds } }),
  suspend: (id) => call(`/api/v2/admin/users/${id}/suspend`, { method: 'POST' }),
  reactivate: (id) => call(`/api/v2/admin/users/${id}/reactivate`, { method: 'POST' }),
  setPermissions: (id, grant, deny) => call(`/api/v2/admin/users/${id}/permissions`, { method: 'PUT', body: { grant, deny } }),
  resetLink: (id) => call(`/api/v2/admin/users/${id}/reset-link`, { method: 'POST' }),
  revokeSessions: (id) => call(`/api/v2/admin/users/${id}/revoke-sessions`, { method: 'POST' }),
  audit: () => call('/api/v2/admin/audit'),
};

export function readResetRoute() {
  if (typeof window === 'undefined') return null;
  if (window.location.pathname !== '/redefinir-senha') return null;
  const token = new URLSearchParams(window.location.search).get('token');
  return token || '';
}

export function leaveResetRoute() {
  if (typeof window !== 'undefined') window.history.replaceState({}, '', '/');
}

export const PASSWORD_RULES = [
  { id: 'len', label: 'Pelo menos 12 caracteres', test: (value) => value.length >= 12 },
  { id: 'letter', label: 'Contém letras', test: (value) => /[A-Za-z]/.test(value) },
  { id: 'other', label: 'Contém número ou símbolo', test: (value) => /[0-9\W_]/.test(value) },
  { id: 'varied', label: 'Não é repetitiva', test: (value) => new Set(value).size >= 5 },
];

export const ROLE_LABELS = {
  superadmin: 'Superadmin',
  administrador: 'Administrador',
  gestor_rede: 'Gestor de rede',
  franqueado: 'Franqueado',
  gerente_loja: 'Gerente de loja',
  funcionario: 'Funcionário',
};
