import { useState } from 'react';
import { IHMonogram } from './ui/IHMonogram.jsx';
import { ThemeToggle } from './ui/ThemeToggle.jsx';
import { friendlyError, loginV2 } from '../utils/auth-v2.js';

// Login individual (usuário ou e-mail + senha). Mensagens de erro são genéricas de propósito (sem enumeração).
export function PortalLoginV2({ onAuthenticated, onForgot, onUseLegacy }) {
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const result = await loginV2(identifier.trim(), password);
      if (result.ok) {
        setPassword('');
        return onAuthenticated(result.data);
      }
      setError(friendlyError(result));
    } catch {
      setError('Não foi possível conectar ao servidor. Verifique sua internet e tente novamente.');
    }
    setBusy(false);
  }

  return (
    <main className="login-shell">
      <ThemeToggle className="theme-toggle-btn theme-toggle-fixed" />
      <section className="login-panel">
        <div className="login-intro">
          <IHMonogram className="login-main-logo" />
          <div className="login-intro-content">
            <span className="login-kicker">OPERAÇÃO</span>
            <h1>Portal de Itens<br /><strong>Pausados <b>×</b> Ativos</strong></h1>
            <p>Visibilidade para agir rápido e manter o cardápio da rede sempre disponível.</p>
          </div>
          <div className="login-brand-list" aria-label="Marcas acompanhadas">
            <span>Ital in House</span><span>Fast Food Caipira</span><span>City Burger</span><span>Green</span>
          </div>
        </div>
        <div className="login-access">
          <div className="login-access-heading">
            <span className="eyebrow">ACESSO AO PAINEL</span>
            <h2>Bem-vindo de volta</h2>
            <p>Entre com o seu usuário pessoal. Cada acesso é individual e fica registrado.</p>
          </div>
          <form onSubmit={submit} className="login-form" noValidate>
            <label htmlFor="portal-identifier">Usuário ou e-mail</label>
            <input id="portal-identifier" type="text" autoComplete="username" autoCapitalize="none" spellCheck={false}
              value={identifier} placeholder="seu.usuario ou voce@empresa.com.br" maxLength={254}
              onChange={(event) => setIdentifier(event.target.value)} autoFocus />
            <label htmlFor="portal-password">Senha</label>
            <input id="portal-password" type="password" autoComplete="current-password" value={password} maxLength={256}
              placeholder="Digite sua senha" onChange={(event) => setPassword(event.target.value)} />
            {error && <div className="login-error" role="alert">{error}</div>}
            <button type="submit" disabled={busy || !identifier.trim() || !password}>{busy ? 'Validando…' : 'Entrar'}</button>
          </form>
          <div className="av2-links">
            <button type="button" className="av2-link" onClick={onForgot}>Esqueci minha senha</button>
            {onUseLegacy && (
              <button type="button" className="av2-link av2-link-muted" onClick={onUseLegacy}>
                Usar a senha compartilhada (acesso provisório)
              </button>
            )}
          </div>
          <div className="login-security">
            <span aria-hidden="true">✓</span>
            <small>Acesso protegido. Sua sessão expira por inatividade ou ao sair.</small>
          </div>
        </div>
      </section>
      <footer className="login-footer">IH · INTELIGÊNCIA OPERACIONAL</footer>
    </main>
  );
}
