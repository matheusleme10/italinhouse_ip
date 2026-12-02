import { useEffect, useState } from 'react';
import { ThemeToggle } from './ui/ThemeToggle.jsx';
import { PasswordFields, passwordReady } from './PasswordFields.jsx';
import {
  checkResetToken, confirmPasswordReset, friendlyError, leaveResetRoute, requestPasswordReset,
} from '../utils/auth-v2.js';

// "Esqueci minha senha": resposta SEMPRE igual (não revela se a conta existe).
export function ForgotPassword({ onBack }) {
  const [identifier, setIdentifier] = useState('');
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState('');

  async function submit(event) {
    event.preventDefault();
    if (busy || !identifier.trim()) return;
    setBusy(true);
    setError('');
    try {
      const result = await requestPasswordReset(identifier.trim());
      if (result.ok || result.status === 202) setSent(true);
      else setError(friendlyError(result));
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
        <span className="eyebrow">RECUPERAÇÃO DE ACESSO</span>
        <h1>Esqueci minha senha</h1>
        {sent ? (
          <>
            <p>Se a conta existir e tiver um e-mail cadastrado, enviaremos as instruções (o link vale por 30 minutos).
              Se preferir, peça ao administrador um link individual de redefinição.</p>
            <button className="identity-back" type="button" onClick={onBack}>Voltar ao login</button>
          </>
        ) : (
          <>
            <p>Informe seu usuário ou e-mail. Você receberá um link temporário de uso único.</p>
            <form onSubmit={submit} noValidate>
              <label htmlFor="forgot-identifier">Usuário ou e-mail</label>
              <input id="forgot-identifier" value={identifier} autoComplete="username" maxLength={254}
                onChange={(event) => setIdentifier(event.target.value)} autoFocus />
              {error && <div className="identity-error" role="alert">{error}</div>}
              <button disabled={busy || !identifier.trim()}>{busy ? 'Enviando…' : 'Enviar instruções'}</button>
            </form>
            <button className="identity-back" type="button" onClick={onBack}>← Voltar ao login</button>
          </>
        )}
      </section>
    </main>
  );
}

// Abertura do link individual: valida o token no servidor e define a nova senha (uso único).
export function ResetPassword({ token, onFinished }) {
  const [state, setState] = useState('checking');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [problems, setProblems] = useState([]);

  useEffect(() => {
    let cancelled = false;
    if (!token) { setState('invalid'); return undefined; }
    checkResetToken(token)
      .then((result) => { if (!cancelled) setState(result.ok && result.data?.valid ? 'ready' : 'invalid'); })
      .catch(() => { if (!cancelled) setState('invalid'); });
    return () => { cancelled = true; };
  }, [token]);

  async function submit(event) {
    event.preventDefault();
    if (busy || !passwordReady(password, confirm)) return;
    setBusy(true);
    setError('');
    setProblems([]);
    try {
      const result = await confirmPasswordReset(token, password);
      if (result.ok) { setState('done'); setPassword(''); setConfirm(''); }
      else if (result.status === 422 && result.data?.detail?.problems) setProblems(result.data.detail.problems);
      else if (result.status === 401) setState('invalid');
      else setError(friendlyError(result, 'Não foi possível redefinir a senha.'));
    } catch {
      setError('Não foi possível conectar ao servidor.');
    }
    setBusy(false);
  }

  function finish() { leaveResetRoute(); onFinished(); }

  return (
    <main className="identity-shell">
      <ThemeToggle className="theme-toggle-btn theme-toggle-fixed" />
      <section className="identity-card">
        <div className="identity-mark">IH</div>
        <span className="eyebrow">REDEFINIÇÃO DE SENHA</span>
        {state === 'checking' && <><h1>Validando link…</h1><p>Aguarde um instante.</p></>}
        {state === 'invalid' && (
          <>
            <h1>Link inválido ou expirado</h1>
            <p>Este link já foi usado, expirou ou foi substituído por outro mais recente. Solicite um novo link ao administrador.</p>
            <button className="identity-back" type="button" onClick={finish}>Ir para o login</button>
          </>
        )}
        {state === 'done' && (
          <>
            <h1>Senha redefinida</h1>
            <p>Pronto! Entre com a sua nova senha. Todas as sessões anteriores foram encerradas.</p>
            <button type="button" onClick={finish}>Ir para o login</button>
          </>
        )}
        {state === 'ready' && (
          <>
            <h1>Escolha uma nova senha</h1>
            <p>Esta senha será só sua. O link só funciona uma vez.</p>
            <form onSubmit={submit} noValidate>
              <PasswordFields password={password} confirm={confirm} onPassword={setPassword} onConfirm={setConfirm} idPrefix="reset" />
              {problems.length > 0 && <div className="identity-error" role="alert">{problems.map((item) => <div key={item}>{item}</div>)}</div>}
              {error && <div className="identity-error" role="alert">{error}</div>}
              <button disabled={busy || !passwordReady(password, confirm)}>{busy ? 'Salvando…' : 'Redefinir senha'}</button>
            </form>
          </>
        )}
      </section>
    </main>
  );
}
