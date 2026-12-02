"""Serviço de autenticação individual (login por usuário OU e-mail, Argon2id).

Sessão = token assinado + REVALIDAÇÃO do usuário a cada requisição (ativo? papel válido? senha mudou?).
Revogação: impressão do hash (`pwf`), `valid_after` por usuário e lista de `sid` revogados (SecurityStore).
Garantias testadas: erro uniforme (sem enumeração), tempo equalizado com hash fictício, bloqueio por conta e por IP,
papel inválido/desconhecido nunca autentica, primeiro acesso só troca senha, troca de senha derruba as demais
sessões, link de redefinição de uso único com expiração, nenhum segredo em eventos.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Callable

from .. import passwords as pw
from ..ports import EventSink, SecurityStore, UserRepository
from ..roles import ADMIN_ROLES, RoleCatalog
from ..tokens import SessionPolicy, TokenError, TokenSigner, idle_expired, new_session_claims

PUBLIC_ERROR = "Credenciais inválidas ou sessão expirada."
RESET_TTL_SECONDS = 30 * 60


class AuthError(Exception):
    """Sempre a MESMA mensagem pública; a causa real vai só para o evento de auditoria."""

    def __str__(self) -> str:
        return PUBLIC_ERROR


class TooManyAttempts(Exception):
    def __init__(self, retry_after: int):
        super().__init__("Muitas tentativas.")
        self.retry_after = max(1, int(retry_after))


class PasswordChangeRequired(Exception):
    """Sessão de primeiro acesso tentando usar qualquer rota que não seja a troca de senha."""


class WeakPassword(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class AuthConfig:
    account_max_failures: int = 5
    account_window: int = 15 * 60
    account_lock_seconds: int = 15 * 60
    ip_max_failures: int = 20
    ip_window: int = 15 * 60
    forgot_account_max: int = 5
    forgot_ip_max: int = 20
    forgot_window: int = 60 * 60
    max_identifier_len: int = 254
    max_password_len: int = 256


@dataclass(frozen=True)
class Session:
    user: dict                  # linha ATUAL do usuário SEM o hash
    claims: dict
    role: str                   # papel canônico
    must_change_password: bool
    csrf: str
    refreshed_token: str | None = None


def public_user(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "password_hash"}


class AuthService:
    def __init__(self, users: UserRepository, security: SecurityStore, signer: TokenSigner, events: EventSink,
                 catalog: RoleCatalog, *, clock: Callable[[], float], policy: SessionPolicy | None = None,
                 config: AuthConfig | None = None):
        self.users, self.security, self.signer, self.events = users, security, signer, events
        self.catalog, self.clock = catalog, clock
        self.policy, self.cfg = policy or SessionPolicy(), config or AuthConfig()

    # ------------------------------------------------------------------ login
    def login(self, identifier: object, password: object, *, ip: str = "") -> tuple[str, Session]:
        now = self.clock()
        cfg = self.cfg
        ip_key = f"ip:{ip or '?'}"
        if self.security.failures(ip_key, now, cfg.ip_window) >= cfg.ip_max_failures:
            self.events.emit("login_limite_ip", ip=ip)
            raise TooManyAttempts(cfg.ip_window)

        ok_input = (isinstance(identifier, str) and isinstance(password, str)
                    and 0 < len(identifier.strip()) <= cfg.max_identifier_len
                    and 0 < len(password) <= cfg.max_password_len)
        uname = identifier.strip().casefold() if ok_input else ""
        acct_key = f"acct:{uname}"
        locked = self.security.locked_until(acct_key) > now

        user = self.users.get_by_login(uname) if (ok_input and uname) else None
        stored = (user or {}).get("password_hash") if user else None
        # Sempre UM cálculo de hash (inexistente usa o fictício) => tempo equalizado.
        unsupported = False
        password_ok = False
        try:
            result = pw.verify_password(password if ok_input else "x", stored if user and stored else pw.DUMMY_HASH)
            password_ok = result.ok and user is not None and ok_input
        except pw.UnsupportedHashFormat as exc:
            unsupported = user is not None
            if unsupported:
                self.events.emit("login_falha", motivo="formato_de_senha_nao_suportado", formato=str(exc),
                                 user_id=user.get("id"))
                pw.verify_password("x", pw.DUMMY_HASH)         # mantém o custo de tempo

        reason = None
        if not ok_input or user is None:
            reason = "usuario_inexistente_ou_entrada_invalida"
        elif locked:
            reason = "conta_bloqueada"
        elif unsupported or not password_ok:
            reason = "senha_incorreta"
        elif user.get("is_active") is not True:
            reason = "conta_inativa"
        else:
            resolution = self.catalog.resolve(user.get("role"))
            if not resolution.usable:
                reason = f"papel_{resolution.status}"

        if reason:
            self._register_failure(acct_key, ip_key, now, reason, user)
            raise AuthError()

        self.security.clear(acct_key)
        resolution = self.catalog.resolve(user.get("role"))
        if resolution.needs_data_fix:
            self.events.emit("role_normalizado", user_id=user["id"], recebido=str(user.get("role")),
                             canonico=resolution.canonical)
        claims = new_session_claims(user["id"], self.signer.password_fingerprint(user["password_hash"]),
                                    self.policy, now)
        claims["iat"] = now
        token = self.signer.sign("session", claims)
        self.events.emit("login_ok", user_id=user["id"], papel=resolution.canonical, ip=ip,
                         primeiro_acesso=bool(user.get("is_first_login")))
        return token, Session(public_user(user), claims, resolution.canonical,
                              user.get("is_first_login") is True, self.signer.csrf_token(claims["sid"]))

    def _register_failure(self, acct_key: str, ip_key: str, now: float, reason: str, user: dict | None) -> None:
        cfg = self.cfg
        count = self.security.add_failure(acct_key, now, cfg.account_window)
        self.security.add_failure(ip_key, now, cfg.ip_window)
        if count >= cfg.account_max_failures:
            self.security.lock(acct_key, now + cfg.account_lock_seconds)
            self.events.emit("conta_bloqueada", user_id=(user or {}).get("id"), tentativas=count)
        self.events.emit("login_falha", motivo=reason, user_id=(user or {}).get("id"))

    # ------------------------------------------------------------------ sessão (a cada requisição)
    def authenticate(self, token: object, *, allow_first_login: bool = False) -> Session:
        now = self.clock()
        try:
            if not isinstance(token, str) or not token:
                raise AuthError()
            claims = self.signer.verify("session", token, now=now)
        except TokenError:
            raise AuthError() from None
        uid = claims.get("uid")
        if not isinstance(uid, int) or isinstance(uid, bool):
            raise AuthError()
        if self.security.is_sid_revoked(uid, str(claims.get("sid")), now):
            self.events.emit("sessao_negada", motivo="sid_revogado", user_id=uid)
            raise AuthError()
        user = self.users.get_by_id(uid)
        if user is None or user.get("is_active") is not True:
            self.events.emit("sessao_negada", motivo="conta_inexistente_ou_inativa", user_id=uid)
            raise AuthError()
        resolution = self.catalog.resolve(user.get("role"))
        if not resolution.usable:
            self.events.emit("sessao_negada", motivo=f"papel_{resolution.status}", user_id=uid)
            raise AuthError()
        if claims.get("pwf") != self.signer.password_fingerprint(user.get("password_hash") or ""):
            self.events.emit("sessao_negada", motivo="senha_alterada", user_id=uid)
            raise AuthError()
        if claims.get("iat", 0) <= self.security.valid_after(uid):
            self.events.emit("sessao_negada", motivo="sessoes_encerradas", user_id=uid)
            raise AuthError()
        if idle_expired(claims, self.policy, now, admin=resolution.canonical in ADMIN_ROLES):
            self.events.emit("sessao_negada", motivo="inatividade", user_id=uid)
            raise AuthError()

        first = user.get("is_first_login") is True
        if first and not allow_first_login:
            raise PasswordChangeRequired()

        refreshed = None
        if now - claims["seen"] >= self.policy.refresh_after_seconds:
            claims = {**claims, "seen": int(now)}
            refreshed = self.signer.sign("session", claims)
        return Session(public_user(user), claims, resolution.canonical, first,
                       self.signer.csrf_token(claims["sid"]), refreshed)

    def check_csrf(self, session: Session, header_value: object) -> None:
        if not isinstance(header_value, str) or not hmac.compare_digest(header_value, session.csrf):
            self.events.emit("csrf_negado", user_id=session.user.get("id"))
            raise AuthError()

    # ------------------------------------------------------------------ encerramento
    def logout(self, session: Session) -> None:
        self.security.revoke_sid(session.user["id"], session.claims["sid"], session.claims["exp"])
        self.events.emit("logout", user_id=session.user["id"])

    def logout_all(self, user_id: int, *, by: int | None = None) -> None:
        self.security.set_valid_after(user_id, self.clock())
        self.events.emit("logout_todas_sessoes" if by is None else "sessoes_revogadas_admin", user_id=user_id, por=by)

    # ------------------------------------------------------------------ troca de senha / primeiro acesso
    def change_password(self, session: Session, current_password: object, new_password: object) -> tuple[str, Session]:
        if not isinstance(new_password, str) or not isinstance(current_password, (str, type(None))):
            raise WeakPassword(["Entrada inválida."])
        row = self.users.get_by_id(session.user["id"])
        if row is None or row.get("is_active") is not True:
            raise AuthError()
        first = row.get("is_first_login") is True
        if not first:
            if not isinstance(current_password, str):
                raise AuthError()
            try:
                current_ok = pw.verify_password(current_password, row.get("password_hash")).ok
            except pw.UnsupportedHashFormat:
                current_ok = False
            if not current_ok:
                self.events.emit("troca_senha_falha", user_id=row["id"], motivo="senha_atual_incorreta")
                raise AuthError()
        problems = pw.validate_new_password(new_password, username=row.get("username", ""), email=row.get("email") or "")
        try:
            if row.get("password_hash") and pw.verify_password(new_password, row["password_hash"]).ok:
                problems.append("A nova senha deve ser diferente da atual.")
        except pw.UnsupportedHashFormat:
            pass
        if problems:
            raise WeakPassword(problems)
        # Pode levantar WritesDisabled (escrita no banco ainda não autorizada) — nada é gravado nesse caso.
        if not self.users.set_password(row["id"], pw.hash_password(new_password), expected_old_hash=row["password_hash"]):
            raise AuthError()
        now = self.clock()
        self.security.set_valid_after(row["id"], now)
        self.events.emit("senha_alterada", user_id=row["id"], primeiro_acesso=first)
        fresh = self.users.get_by_id(row["id"])
        claims = new_session_claims(row["id"], self.signer.password_fingerprint(fresh["password_hash"]), self.policy, now)
        claims["iat"] = now + 0.001
        token = self.signer.sign("session", claims)
        return token, Session(public_user(fresh), claims, session.role, False, self.signer.csrf_token(claims["sid"]))

    # ------------------------------------------------------------------ link de redefinição (uso único, expira)
    def issue_reset_token(self, user_id: int, *, by: int | None = None, reason: str = "admin") -> str:
        """Gera o link individual. Só o link mais recente vale; o uso troca o hash e invalida os demais."""
        row = self.users.get_by_id(user_id)
        if row is None or row.get("is_active") is not True or not self.catalog.resolve(row.get("role")).usable:
            raise AuthError()
        now = self.clock()
        base = max(now, self.security.reset_not_before(user_id) + 0.002)   # estritamente crescente: o novo link anula os anteriores
        self.security.set_reset_not_before(user_id, base)
        claims = {"uid": user_id, "iat": base + 0.001, "exp": int(now) + RESET_TTL_SECONDS,
                  "rpf": self.signer.password_fingerprint(row["password_hash"])}
        self.events.emit("reset_link_emitido", user_id=user_id, por=by, origem=reason)
        return self.signer.sign("reset", claims)

    def _verify_reset(self, token: object) -> tuple[dict, dict]:
        now = self.clock()
        try:
            if not isinstance(token, str) or not token:
                raise AuthError()
            claims = self.signer.verify("reset", token, now=now)
        except TokenError:
            raise AuthError() from None
        uid = claims.get("uid")
        if not isinstance(uid, int) or isinstance(uid, bool):
            raise AuthError()
        row = self.users.get_by_id(uid)
        if row is None or row.get("is_active") is not True or not self.catalog.resolve(row.get("role")).usable:
            self.events.emit("reset_negado", motivo="conta_indisponivel", user_id=uid)
            raise AuthError()
        if claims.get("rpf") != self.signer.password_fingerprint(row.get("password_hash") or ""):
            self.events.emit("reset_negado", motivo="link_ja_usado", user_id=uid)
            raise AuthError()
        if claims.get("iat", 0) <= self.security.reset_not_before(uid):
            self.events.emit("reset_negado", motivo="link_substituido", user_id=uid)
            raise AuthError()
        return claims, row

    def check_reset_token(self, token: object) -> bool:
        try:
            self._verify_reset(token)
            return True
        except AuthError:
            return False

    def confirm_reset(self, token: object, new_password: object) -> None:
        if not isinstance(new_password, str):
            raise WeakPassword(["Entrada inválida."])
        _, row = self._verify_reset(token)
        problems = pw.validate_new_password(new_password, username=row.get("username", ""), email=row.get("email") or "")
        try:
            if row.get("password_hash") and pw.verify_password(new_password, row["password_hash"]).ok:
                problems.append("A nova senha deve ser diferente da atual.")
        except pw.UnsupportedHashFormat:
            pass
        if problems:
            raise WeakPassword(problems)
        if not self.users.set_password(row["id"], pw.hash_password(new_password), expected_old_hash=row["password_hash"]):
            self.events.emit("reset_negado", motivo="corrida_link_usado", user_id=row["id"])
            raise AuthError()
        self.security.set_valid_after(row["id"], self.clock())          # derruba qualquer sessão existente
        self.events.emit("senha_redefinida", user_id=row["id"])

    def request_reset(self, identifier: object, *, ip: str = "") -> tuple[dict | None, str | None]:
        """"Esqueci minha senha": limitado por conta e por IP; devolve (usuário, token) SOMENTE para o chamador
        enviar por e-mail — a resposta HTTP é sempre a mesma (sem enumeração)."""
        now = self.clock()
        cfg = self.cfg
        ip_key, uname = f"fip:{ip or '?'}", (identifier.strip().casefold() if isinstance(identifier, str) else "")
        acct_key = f"facct:{uname}"
        if (self.security.failures(ip_key, now, cfg.forgot_window) >= cfg.forgot_ip_max
                or self.security.failures(acct_key, now, cfg.forgot_window) >= cfg.forgot_account_max):
            self.events.emit("reset_limite", ip=ip)
            return None, None
        self.security.add_failure(ip_key, now, cfg.forgot_window)
        self.security.add_failure(acct_key, now, cfg.forgot_window)
        if not uname or len(uname) > cfg.max_identifier_len:
            return None, None
        user = self.users.get_by_login(uname)
        if user is None or user.get("is_active") is not True or not self.catalog.resolve(user.get("role")).usable:
            self.events.emit("reset_solicitado", user_id=(user or {}).get("id"), resultado="ignorado")
            return None, None
        self.events.emit("reset_solicitado", user_id=user["id"], resultado="emitido")
        return public_user(user), self.issue_reset_token(user["id"], reason="esqueci_senha")
