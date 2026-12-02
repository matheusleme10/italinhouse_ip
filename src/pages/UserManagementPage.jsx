import { useCallback, useEffect, useMemo, useState } from 'react';
import { ROLE_LABELS, adminApi, friendlyError } from '../utils/auth-v2.js';

const roleLabel = (role) => ROLE_LABELS[role] || 'Perfil inválido';
const formatDate = (ts) => (ts ? new Date(ts * 1000).toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo' }) : '—');
const EVENT_LABELS = {
  usuario_criado: 'Usuário criado', usuario_atualizado: 'Dados alterados', papel_alterado: 'Perfil alterado',
  unidades_alteradas: 'Lojas alteradas', usuario_suspenso: 'Conta suspensa', usuario_reativado: 'Conta reativada',
  reset_link_emitido: 'Link de redefinição emitido', sessoes_revogadas_admin: 'Sessões encerradas',
  senha_alterada: 'Senha alterada', senha_redefinida: 'Senha redefinida', conta_bloqueada: 'Conta bloqueada (tentativas)',
  login_ok: 'Login', login_falha: 'Falha de login', logout: 'Logout', logout_todas_sessoes: 'Todas as sessões encerradas',
  permissoes_alteradas: 'Permissões alteradas',
};

// Gestão de Usuários e Acessos. Toda regra (quem pode o quê) é aplicada no SERVIDOR; aqui só se apresenta.
// Nenhuma senha/hash chega ao navegador — o administrador só gera links individuais de redefinição.
export function UserManagementPage({ me }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState('');
  const [view, setView] = useState('users');
  const [selectedId, setSelectedId] = useState(null);
  const [creating, setCreating] = useState(false);
  const [audit, setAudit] = useState(null);
  const [link, setLink] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    const result = await adminApi.overview().catch(() => null);
    if (result?.ok) { setData(result.data); setError(''); } else setError(friendlyError(result, 'Não foi possível carregar os usuários.'));
    setLoading(false);
  }, []);
  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (view !== 'audit') return;
    adminApi.audit().then((result) => {
      if (result.ok) setAudit(result.data.events); else setError(friendlyError(result));
    }).catch(() => setError('Não foi possível carregar o histórico.'));
  }, [view]);

  const users = useMemo(() => {
    const text = query.trim().toLocaleLowerCase('pt-BR');
    return (data?.users || []).filter((user) => !text || [user.username, user.email, user.nome, roleLabel(user.role)]
      .some((field) => String(field || '').toLocaleLowerCase('pt-BR').includes(text)));
  }, [data, query]);
  const selected = (data?.users || []).find((user) => user.id === selectedId) || null;
  const caps = data?.capabilities || {};

  async function run(action, success) {
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await action();
      if (!result.ok) { setError(friendlyError(result)); return null; }
      if (success) setNotice(success);
      await load();
      return result;
    } catch {
      setError('Não foi possível concluir a ação.');
      return null;
    } finally { setBusy(false); }
  }

  async function makeLink(user) {
    const result = await run(() => adminApi.resetLink(user.id));
    if (result) setLink({ user: user.username, url: result.data.url, minutes: result.data.expiresInMinutes });
  }

  return (
    <section className="access-page">
      <header className="access-hero">
        <div>
          <span className="eyebrow">SEGURANÇA</span>
          <h1>Usuários e Acessos</h1>
          <p>Contas individuais, perfis e lojas. Senhas nunca são exibidas: você gera um link temporário de uso único.</p>
        </div>
        <button type="button" onClick={() => { setCreating(true); setSelectedId(null); setLink(null); }} disabled={!data}>Novo usuário</button>
      </header>

      {data && !caps.writesEnabled && (
        <div className="av2-banner" role="status">As alterações estão <strong>bloqueadas</strong>: a gravação no banco ainda não foi autorizada pelo responsável. A consulta continua disponível.</div>
      )}
      {data && !caps.unitsRegistryReady && (
        <div className="av2-banner" role="status">Nenhuma loja está liberada para perfis restritos: o tipo de ID oficial das unidades ainda não foi confirmado.</div>
      )}
      {error && <div className="identity-error" role="alert">{error}</div>}
      {notice && <div className="access-success" role="status">{notice}</div>}
      {link && (
        <div className="av2-link-box" role="status">
          <strong>Link de redefinição para {link.user}</strong>
          <p>Mostrado uma única vez. Vale por {link.minutes} minutos, funciona uma vez e substitui qualquer link anterior. Envie por um canal seguro.</p>
          <input readOnly value={link.url} onFocus={(event) => event.target.select()} aria-label="Link de redefinição" />
          <div>
            <button type="button" onClick={() => navigator.clipboard?.writeText(link.url)}>Copiar link</button>
            <button type="button" className="av2-secondary" onClick={() => setLink(null)}>Ocultar</button>
          </div>
        </div>
      )}

      <div className="access-kpis">
        <article><small>Usuários</small><strong>{data?.users?.length ?? '—'}</strong></article>
        <article><small>Ativos</small><strong>{data ? data.users.filter((user) => user.isActive).length : '—'}</strong></article>
        <article><small>Aguardando 1º acesso</small><strong>{data ? data.users.filter((user) => user.isFirstLogin).length : '—'}</strong></article>
        <article><small>Lojas disponíveis</small><strong>{data?.units?.length ?? '—'}</strong></article>
      </div>

      <nav className="av2-tabs" aria-label="Seções">
        <button type="button" className={view === 'users' ? 'active' : ''} onClick={() => setView('users')}>Usuários</button>
        <button type="button" className={view === 'audit' ? 'active' : ''} onClick={() => setView('audit')}>Histórico de alterações</button>
      </nav>

      {view === 'users' && (
        <div className="av2-grid">
          <section className="access-table-card">
            <div className="access-toolbar">
              <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Pesquisar usuário, e-mail ou perfil…" />
              <span>{users.length} usuário(s)</span>
            </div>
            {loading ? <div className="access-empty">Carregando…</div> : (
              <div className="access-table-wrap"><table className="access-table">
                <thead><tr><th>Usuário</th><th>Perfil</th><th>Lojas</th><th>Situação</th></tr></thead>
                <tbody>{users.map((user) => (
                  <tr key={user.id} className={user.id === selectedId ? 'av2-row-selected' : ''}
                    onClick={() => { setSelectedId(user.id); setCreating(false); setLink(null); }} tabIndex={0}
                    onKeyDown={(event) => { if (event.key === 'Enter') { setSelectedId(user.id); setCreating(false); } }}>
                    <td><strong>{user.nome || user.username}</strong><small>{user.username}{user.email ? ` · ${user.email}` : ''}</small></td>
                    <td>{roleLabel(user.role)}{user.roleNeedsFix && <small>valor do banco fora do padrão</small>}</td>
                    <td>{user.units.length ? `${user.units.length} loja(s)` : (['superadmin', 'administrador'].includes(user.role) ? 'Rede toda' : 'Nenhuma')}</td>
                    <td><span className={`status-pill ${user.isActive ? 'active' : 'paused'}`}>{user.isActive ? (user.isFirstLogin ? 'Aguardando 1º acesso' : 'Ativo') : 'Suspenso'}</span></td>
                  </tr>
                ))}</tbody>
              </table>{!users.length && <div className="access-empty">Nenhum usuário encontrado.</div>}</div>
            )}
          </section>

          {creating && data && (
            <CreateUser data={data} busy={busy} onCancel={() => setCreating(false)}
              onCreate={async (body) => { const r = await run(() => adminApi.create(body), 'Usuário criado. Gere o link de redefinição para ele definir a senha.'); if (r) { setCreating(false); setSelectedId(r.data.id); } }} />
          )}
          {selected && !creating && (
            <EditUser key={selected.id} user={selected} data={data} me={me} busy={busy}
              onSaveRole={(role) => run(() => adminApi.update(selected.id, { role }), 'Perfil atualizado. A pessoa precisará entrar novamente.')}
              onSaveUnits={(ids) => run(() => adminApi.setUnits(selected.id, ids), 'Lojas atualizadas.')}
              onToggle={() => run(() => (selected.isActive ? adminApi.suspend(selected.id) : adminApi.reactivate(selected.id)), selected.isActive ? 'Conta suspensa e sessões encerradas.' : 'Conta reativada.')}
              onLink={() => makeLink(selected)}
              onRevoke={() => run(() => adminApi.revokeSessions(selected.id), 'Todas as sessões da pessoa foram encerradas.')}
              onPermissions={(grant, deny) => run(() => adminApi.setPermissions(selected.id, grant, deny), 'Permissões atualizadas.')} />
          )}
        </div>
      )}

      {view === 'audit' && (
        <section className="access-table-card">
          {!audit ? <div className="access-empty">Carregando…</div> : (
            <div className="access-table-wrap"><table className="access-table">
              <thead><tr><th>Quando</th><th>Evento</th><th>Conta</th><th>Por</th><th>Detalhe</th></tr></thead>
              <tbody>{audit.map((event, index) => (
                <tr key={`${event.ts}-${index}`}>
                  <td>{formatDate(event.ts)}</td><td>{EVENT_LABELS[event.type] || event.type}</td>
                  <td>{event.user_id ?? '—'}</td><td>{event.por ?? '—'}</td>
                  <td><small>{[event.papel_antes && `${event.papel_antes} → ${event.papel_depois}`,
                    event.unidades_depois && `lojas: ${(event.unidades_depois || []).join(', ') || 'nenhuma'}`,
                    event.motivo].filter(Boolean).join(' · ') || '—'}</small></td>
                </tr>
              ))}</tbody>
            </table>{!audit.length && <div className="access-empty">Sem eventos registrados.</div>}</div>
          )}
        </section>
      )}
    </section>
  );
}

function UnitChecklist({ units, value, onChange, disabled }) {
  const [filter, setFilter] = useState('');
  const shown = units.filter((unit) => !filter || String(unit.name || '').toLocaleLowerCase('pt-BR').includes(filter.toLocaleLowerCase('pt-BR')));
  return (
    <div className="av2-units">
      <input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filtrar lojas…" aria-label="Filtrar lojas" />
      <div className="av2-units-list">
        {shown.map((unit) => (
          <label key={unit.id}>
            <input type="checkbox" disabled={disabled} checked={value.includes(unit.id)}
              onChange={(event) => onChange(event.target.checked ? [...value, unit.id].sort((a, b) => a - b) : value.filter((id) => id !== unit.id))} />
            <span>{unit.name || `Unidade ${unit.id}`}</span>
          </label>
        ))}
        {!shown.length && <small>Nenhuma loja disponível para você.</small>}
      </div>
      <small>{value.length} selecionada(s)</small>
    </div>
  );
}

function CreateUser({ data, busy, onCreate, onCancel }) {
  const [form, setForm] = useState({ username: '', email: '', nome: '', role: data.assignableRoles.includes('funcionario') ? 'funcionario' : data.assignableRoles[0] || '', unitIds: [] });
  const set = (patch) => setForm((current) => ({ ...current, ...patch }));
  const needsUnits = !['superadmin', 'administrador', 'gestor_rede'].includes(form.role);
  const valid = /^[a-z0-9][a-z0-9._-]{2,39}$/.test(form.username) && form.role && (!needsUnits || form.unitIds.length > 0);
  return (
    <aside className="access-domain-card av2-panel">
      <div className="access-section-heading"><div><h2>Novo usuário</h2><p>A pessoa define a própria senha pelo link que você gerar depois.</p></div></div>
      <label htmlFor="nu-username">Usuário (minúsculas, números, . _ -)</label>
      <input id="nu-username" value={form.username} maxLength={40} autoCapitalize="none" onChange={(event) => set({ username: event.target.value.toLowerCase() })} />
      <label htmlFor="nu-nome">Nome</label>
      <input id="nu-nome" value={form.nome} maxLength={120} onChange={(event) => set({ nome: event.target.value })} />
      <label htmlFor="nu-email">E-mail</label>
      <input id="nu-email" type="email" value={form.email} maxLength={254} onChange={(event) => set({ email: event.target.value })} />
      <label htmlFor="nu-role">Perfil</label>
      <select id="nu-role" value={form.role} onChange={(event) => set({ role: event.target.value })}>
        {data.assignableRoles.map((role) => <option key={role} value={role}>{roleLabel(role)}</option>)}
      </select>
      {needsUnits && (<><label>Lojas</label><UnitChecklist units={data.units} value={form.unitIds} onChange={(unitIds) => set({ unitIds })} /></>)}
      <div className="av2-actions">
        <button type="button" disabled={busy || !valid} onClick={() => onCreate({ username: form.username, email: form.email || null, nome: form.nome || null, role: form.role, unitIds: form.unitIds })}>
          {busy ? 'Salvando…' : 'Criar usuário'}</button>
        <button type="button" className="av2-secondary" onClick={onCancel}>Cancelar</button>
      </div>
    </aside>
  );
}

function EditUser({ user, data, me, busy, onSaveRole, onSaveUnits, onToggle, onLink, onRevoke, onPermissions }) {
  const [role, setRole] = useState(user.role || '');
  const [unitIds, setUnitIds] = useState(user.unitIds);
  const [grant, setGrant] = useState(user.permissionOverrides?.grant || []);
  const [deny, setDeny] = useState(user.permissionOverrides?.deny || []);
  const isSelf = me?.user?.id === user.id;
  const network = ['superadmin', 'administrador'].includes(user.role);
  const editable = data.capabilities.writesEnabled && !isSelf;
  const toggle = (list, setList, code) => setList(list.includes(code) ? list.filter((item) => item !== code) : [...list, code]);
  return (
    <aside className="access-domain-card av2-panel">
      <div className="access-section-heading"><div><h2>{user.nome || user.username}</h2>
        <p>{user.username}{user.email ? ` · ${user.email}` : ''}</p></div>
        <span className={`status-pill ${user.isActive ? 'active' : 'paused'}`}>{user.isActive ? 'Ativo' : 'Suspenso'}</span></div>

      <label htmlFor="eu-role">Perfil</label>
      <div className="av2-inline">
        <select id="eu-role" value={role} disabled={!editable} onChange={(event) => setRole(event.target.value)}>
          {!user.role && <option value="">Perfil inválido</option>}
          {[...new Set([user.role, ...data.assignableRoles].filter(Boolean))].map((r) => (
            <option key={r} value={r} disabled={!data.assignableRoles.includes(r)}>{roleLabel(r)}</option>))}
        </select>
        <button type="button" disabled={busy || !editable || !role || role === user.role} onClick={() => onSaveRole(role)}>Salvar perfil</button>
      </div>

      <label>Lojas vinculadas</label>
      {network ? <small>Este perfil enxerga a rede toda.</small> : (
        <>
          <UnitChecklist units={data.units} value={unitIds} onChange={setUnitIds} disabled={!editable} />
          <button type="button" disabled={busy || !editable || JSON.stringify(unitIds) === JSON.stringify(user.unitIds)} onClick={() => onSaveUnits(unitIds)}>Salvar lojas</button>
        </>
      )}

      {user.permissionOverrides && (
        <details className="av2-perms">
          <summary>Permissões por funcionalidade (exceções ao perfil)</summary>
          <div className="av2-perm-grid">
            {data.permissionCatalog.map((code) => (
              <div key={code}><span>{code}</span>
                <label><input type="checkbox" checked={grant.includes(code)} disabled={!editable || deny.includes(code)} onChange={() => toggle(grant, setGrant, code)} /> conceder</label>
                <label><input type="checkbox" checked={deny.includes(code)} disabled={!editable || grant.includes(code)} onChange={() => toggle(deny, setDeny, code)} /> negar</label>
              </div>))}
          </div>
          <button type="button" disabled={busy || !editable} onClick={() => onPermissions(grant, deny)}>Salvar permissões</button>
        </details>
      )}
      {!user.permissionOverrides && <small className="av2-hint">Permissões individuais ainda não disponíveis: dependem de uma coluna no banco que aguarda aprovação. Valem as permissões do perfil.</small>}

      <div className="av2-actions">
        <button type="button" disabled={busy || isSelf || !user.isActive} onClick={onLink}>Gerar link de redefinição</button>
        <button type="button" className="av2-secondary" disabled={busy} onClick={onRevoke}>Encerrar sessões</button>
        <button type="button" className={user.isActive ? 'danger-button' : ''} disabled={busy || isSelf || !data.capabilities.writesEnabled} onClick={onToggle}>
          {user.isActive ? 'Suspender conta' : 'Reativar conta'}</button>
      </div>
      {isSelf && <small className="av2-hint">Você não pode alterar ou suspender a própria conta.</small>}
    </aside>
  );
}
