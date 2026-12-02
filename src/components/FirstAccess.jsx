import { useState } from 'react';
import { ThemeToggle } from './ui/ThemeToggle.jsx';
import { PasswordFields, passwordReady } from './PasswordFields.jsx';
import { changePassword, friendlyError, setCsrfToken } from '../utils/auth-v2.js';

// Tela EXCLUSIVA do primeiro acesso: enquanto a senha não for trocada, o servidor recusa qualquer outra rota.
export function FirstAccess({ me, onDone, onCancel }) {
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [problems, setProblems] = useState([]);

  async function submit(event) {
    event.preventDefault();
    if (busy || !passwordReady(password, confirm)) return;
    setBusy(true);
    setError('');
    setProblems([]);
    try {
      const result = await changePassword(null, password);
      if (result.ok) {
        setCsrfToken(result.data?.csrfToken);
        setPassword('');
        setConfirm('');
        return onDone(result.data);
      }
      if (result.status === 422 && result.data?.detail?.problems) setProblems(result.data.detail.problems);
      else setError(friendlyError(result, 'Não foi possível trocar a senha.'));
    } catch {
      setError('Não foi possível conectar ao servidor.');
    }
    setBusy(false);
  }

  return (
    <main className="identity-shell">
      <ThemeToggle className="theme-toggle-btn theme-toggle-fixed" />
      <section className="identity-card">
        <div className="identity-mark">IH</div>
        <span className="eyebrow">PRIMEIRO ACESSO</span>
        <h1>Crie sua senha pessoal</h1>
        <p>Olá{me?.user?.nome ? `, ${me.user.nome}` : ''}. Por segurança, defina agora uma senha só sua. Você só poderá usar o portal depois dessa etapa.</p>
        <form onSubmit={submit} noValidate>
          <PasswordFields password={password} confirm={confirm} onPassword={setPassword} onConfirm={setConfirm} idPrefix="first" />
          {problems.length > 0 && <div className="identity-error" role="alert">{problems.map((item) => <div key={item}>{item}</div>)}</div>}
          {error && <div className="identity-error" role="alert">{error}</div>}
          <button disabled={busy || !passwordReady(password, confirm)}>{busy ? 'Salvando…' : 'Salvar senha e continuar'}</button>
        </form>
        <button className="identity-back" type="button" onClick={onCancel} disabled={busy}>Sair</button>
        <small>🔒 Suas outras sessões serão encerradas quando a senha for alterada.</small>
      </section>
    </main>
  );
}
