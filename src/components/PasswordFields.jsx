import { PASSWORD_RULES } from '../utils/auth-v2.js';

// Campos de nova senha + confirmação com a checklist de requisitos (a validação definitiva é do servidor).
export function PasswordFields({ password, confirm, onPassword, onConfirm, idPrefix = 'pw' }) {
  const mismatch = confirm.length > 0 && password !== confirm;
  return (
    <>
      <label htmlFor={`${idPrefix}-new`}>Nova senha</label>
      <input id={`${idPrefix}-new`} type="password" autoComplete="new-password" value={password} maxLength={128}
        onChange={(event) => onPassword(event.target.value)} aria-describedby={`${idPrefix}-rules`} />
      <ul id={`${idPrefix}-rules`} className="av2-rules" aria-label="Requisitos da senha">
        {PASSWORD_RULES.map((rule) => (
          <li key={rule.id} className={rule.test(password) ? 'ok' : ''}>
            <span aria-hidden="true">{rule.test(password) ? '✓' : '○'}</span> {rule.label}
          </li>
        ))}
      </ul>
      <label htmlFor={`${idPrefix}-confirm`}>Confirme a nova senha</label>
      <input id={`${idPrefix}-confirm`} type="password" autoComplete="new-password" value={confirm} maxLength={128}
        onChange={(event) => onConfirm(event.target.value)} aria-invalid={mismatch} />
      {mismatch && <small className="av2-hint-error" role="alert">As senhas não conferem.</small>}
    </>
  );
}

export const passwordReady = (password, confirm) => (
  PASSWORD_RULES.every((rule) => rule.test(password)) && password === confirm
);
