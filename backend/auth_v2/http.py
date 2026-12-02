"""Camada HTTP do v2: cookie de sessão, Origin/CSRF, rotas `/api/v2/*` e ponte para as rotas legadas.

Cookie: `__Host-ital_sess` (HttpOnly; Secure; SameSite=Strict; Path=/). Em HTTP local (dev) o nome vira `ital_sess`.
Toda resposta de erro de autenticação é uniforme; a causa real vai só para o log. Nada aqui lê `.env`.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import runtime
from .data_scope import AccessScope
from .permissions import effective_permissions
from .repository_pg import DatabaseUnavailable, FeatureBlocked, WritesDisabled
from .services.admin_service import AdminError, AdminService, view_user
from .services.auth_service import (PUBLIC_ERROR, AuthError, PasswordChangeRequired, Session, TooManyAttempts,
                                    WeakPassword)
from .state import StateUnavailable

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SESSION_MAX_AGE = 8 * 3600
UNIT_COOKIE_SUFFIX = "_unit"

router = APIRouter(prefix="/api/v2", tags=["auth-v2"])


# ------------------------------------------------------------------ helpers
def cookie_name(rt) -> str:
    return "__Host-ital_sess" if rt.settings.cookie_secure else "ital_sess"


def unit_cookie_name(rt) -> str:
    return "__Host-ital_unit" if rt.settings.cookie_secure else "ital_unit"


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    return forwarded or (request.client.host if request.client else "unknown")


def _origin_ok(request: Request) -> bool:
    """Escritas autenticadas por cookie só valem se vierem da própria origem (defesa extra além de SameSite)."""
    host = request.headers.get("host", "")
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value:
            try:
                parts = urlsplit(value)
            except ValueError:
                return False
            return bool(parts.netloc) and parts.netloc == host
    return False


def _set_session_cookie(rt, response: Response, token: str) -> None:
    response.set_cookie(cookie_name(rt), token, max_age=SESSION_MAX_AGE, httponly=True,
                        secure=rt.settings.cookie_secure, samesite="strict", path="/")


def _clear_cookies(rt, response: Response) -> None:
    for name in (cookie_name(rt), unit_cookie_name(rt)):
        response.delete_cookie(name, path="/", samesite="strict", secure=rt.settings.cookie_secure, httponly=True)


def _need_runtime() -> "runtime.AuthRuntime":
    if not runtime.enabled():                              # recurso desligado: as rotas v2 "não existem"
        raise HTTPException(status_code=404, detail="Não encontrado.")
    rt = runtime.get_runtime(mailer=_default_mailer())
    if rt is None:
        raise HTTPException(status_code=503, detail="Login individual indisponível.")
    return rt


_MAILER: Callable[[str, str, str], bool] | None = None


def set_mailer(fn: Callable[[str, str, str], bool] | None) -> None:
    global _MAILER
    _MAILER = fn


def _default_mailer():
    return _MAILER


def _problem(exc: Exception) -> HTTPException:
    """Traduz falhas de infraestrutura em respostas seguras (sem detalhes internos)."""
    if isinstance(exc, TooManyAttempts):
        return HTTPException(429, "Muitas tentativas. Aguarde antes de tentar novamente.",
                             headers={"Retry-After": str(exc.retry_after)})
    if isinstance(exc, AuthError):
        return HTTPException(401, PUBLIC_ERROR)
    if isinstance(exc, PasswordChangeRequired):
        return HTTPException(403, "Troca de senha obrigatória.", headers={"X-Auth-Action": "change-password"})
    if isinstance(exc, WritesDisabled):
        return HTTPException(503, "A gravação no banco ainda não foi autorizada pelo responsável.",
                             headers={"X-Auth-Blocked": "db-writes-disabled"})
    if isinstance(exc, FeatureBlocked):
        return HTTPException(501, "Recurso depende de estrutura de banco ainda não aprovada.",
                             headers={"X-Auth-Blocked": "schema"})
    if isinstance(exc, (StateUnavailable, DatabaseUnavailable)):
        return HTTPException(503, "Serviço de autenticação temporariamente indisponível.")
    if isinstance(exc, AdminError):
        return HTTPException(exc.status, exc.message)
    raise exc


def authenticate_request(request: Request, *, allow_first_login: bool = False, require_csrf: bool | None = None) -> Session:
    """Autentica o cookie v2 (cache por requisição). Levanta HTTPException uniforme."""
    rt = _need_runtime()
    cached = getattr(request.state, "v2_session", None)
    if cached is not None:
        if cached.must_change_password and not allow_first_login:
            raise _problem(PasswordChangeRequired())
        return cached
    token = request.cookies.get(cookie_name(rt), "")
    try:
        session = rt.auth.authenticate(token, allow_first_login=allow_first_login)
    except Exception as exc:
        raise _problem(exc) from None
    unsafe = request.method.upper() not in SAFE_METHODS
    if unsafe if require_csrf is None else require_csrf:
        if not _origin_ok(request):
            rt.events.emit("origem_negada", user_id=session.user.get("id"))
            raise HTTPException(403, "Origem não autorizada.")
        try:
            rt.auth.check_csrf(session, request.headers.get("x-csrf-token"))
        except AuthError:
            raise HTTPException(403, "Token de segurança inválido. Recarregue a página.") from None
    request.state.v2_session = session
    request.state.v2_refreshed = session.refreshed_token
    return session


def has_v2_cookie(request: Request) -> bool:
    if not runtime.enabled():
        return False
    return bool(request.cookies.get("__Host-ital_sess") or request.cookies.get("ital_sess"))


def selected_unit(request: Request, rt) -> int | None:
    raw = request.cookies.get(unit_cookie_name(rt), "")
    try:
        body, sig = raw.split(".", 1)
        expected = hmac.new(rt.signer._subkey("unit"), body.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            return None
        return int(body)
    except (ValueError, TypeError, AttributeError):
        return None


def request_scope(request: Request) -> AccessScope:
    """Escopo de dados do usuário v2 desta requisição (recalculado do banco a cada requisição)."""
    rt = _need_runtime()
    session = authenticate_request(request)
    try:
        return rt.scope(session.user, selected_unit(request, rt))
    except Exception as exc:
        raise _problem(exc) from None


ADMIN_LEGACY_ROLES = {"superadmin", "administrador"}


def legacy_role(request: Request) -> str:
    """Papel no vocabulário legado das rotas existentes: 'admin' (gestão da rede) ou 'franchise' (restrito)."""
    session = authenticate_request(request)
    return "admin" if session.role in ADMIN_LEGACY_ROLES else "franchise"


def try_v2(request: Request) -> Session | None:
    """Sessão v2 válida desta requisição; None se não há cookie v2 válido (a rota segue pelo caminho legado).
    Troca de senha pendente (403) e indisponibilidade (503) PROPAGAM — nunca caem para o legado."""
    if not has_v2_cookie(request):
        return None
    try:
        return authenticate_request(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise


def legacy_franchise_context(request: Request, identify_brand: Callable[[str], str], valid_brands: set[str]) -> dict | None:
    """Contexto {brandId, store} das rotas legadas, derivado do que o SERVIDOR autoriza (nunca de cookie livre)."""
    rt = _need_runtime()
    scope = request_scope(request)
    unit_id = scope.selected_unit
    if unit_id is None and len(scope.unit_ids) == 1:
        unit_id = next(iter(scope.unit_ids))
    unit = rt.registry().unit(unit_id) if unit_id is not None else None
    if unit is None:
        return None
    brand = unit.marca if unit.marca in valid_brands else identify_brand(unit.nome_operacional)
    return {"brandId": brand, "store": unit.nome_operacional}


def session_summary(request: Request) -> dict:
    session = authenticate_request(request)
    ident = legacy_identity(request)
    return {"authenticated": True, "role": "admin" if session.role in ADMIN_LEGACY_ROLES else "franchise",
            "identified": True, "identity": ident, "v2": True, "csrfToken": session.csrf}


def legacy_identity(request: Request) -> dict:
    """Identidade para trilhas de auditoria das rotas legadas (nome/e-mail da CONTA, não autodeclarados)."""
    session = authenticate_request(request)
    user = session.user
    return {"name": user.get("nome_completo") or user.get("username"),
            "email": user.get("email") or f"{user.get('username')}@sem-email.local"}


def unit_for_label(scope: AccessScope, label: object, payload: dict | None) -> int | None:
    """Unidade (autorizada) que corresponde a um nome de loja visto pelo usuário, usando só o que o servidor sabe."""
    from .data_scope import Resolver
    res = Resolver(scope)
    direct = res.unit_of(None, label)
    if direct is not None:
        return direct if direct in scope.unit_ids else None
    found: set[int] = set()
    for row in (payload or {}).get("rows", []):
        if isinstance(row, dict):
            entries = [row] + [e for k in ("unitHistory", "catalogRows") for e in (row.get(k) or []) if isinstance(e, dict)]
            for entry in entries:
                if str(entry.get("loja") or entry.get("label") or "") == str(label):
                    uid = res.unit_of(entry, label)
                    if uid is not None:
                        found.add(uid)
    found &= scope.unit_ids
    return next(iter(found)) if len(found) == 1 else None


def store_permission_ok(request: Request, label: object, permission: str, payload: dict | None = None) -> bool:
    """O usuário v2 pode exercer `permission` na loja `label`? Resolve a loja no servidor (nunca confia no navegador)."""
    rt = _need_runtime()
    session = authenticate_request(request)
    scope = request_scope(request)
    if scope.network_wide:
        return permission in effective_permissions(session.user, None, rt.ctx())
    unit = unit_for_label(scope, label, payload)
    return unit is not None and permission in effective_permissions(session.user, unit, rt.ctx())


def has_permission(request: Request, permission: str) -> bool:
    """A conta possui `permission` em ALGUMA unidade autorizada (ou na rede)? Usado em chaves de tela (ex.: Potencial)."""
    rt = _need_runtime()
    session = authenticate_request(request)
    ctx = rt.ctx()
    scope = request_scope(request)
    if permission in effective_permissions(session.user, None, ctx):
        return True
    return any(permission in effective_permissions(session.user, u, ctx) for u in scope.unit_ids)


def logout_request(request: Request) -> None:
    rt = _need_runtime()
    session = authenticate_request(request, allow_first_login=True)
    rt.auth.logout(session)


def select_unit_by_label(request: Request, response: Response, label: object, payload: dict | None) -> int | None:
    """Fixa a unidade de trabalho (cookie assinado) a partir do nome escolhido na tela, resolvido NO SERVIDOR."""
    rt = _need_runtime()
    scope = request_scope(request)
    if scope.network_wide:                                 # gestor de rede sem unidades: vê a rede toda; a escolha é só de tela
        return 0
    unit = unit_for_label(scope, label, payload)
    if unit is None and len(scope.unit_ids) == 1 and not scope.network_wide:
        unit = next(iter(scope.unit_ids))
    if unit is None or unit not in scope.unit_ids:
        return None
    sig = hmac.new(rt.signer._subkey("unit"), str(unit).encode(), hashlib.sha256).hexdigest()[:32]
    response.set_cookie(unit_cookie_name(rt), f"{unit}.{sig}", max_age=SESSION_MAX_AGE, httponly=True,
                        secure=rt.settings.cookie_secure, samesite="strict", path="/")
    return unit


def alert_scopes(request: Request, identify_brand: Callable[[str], str], valid_brands: set[str],
                 store_key: Callable[[str], str]) -> dict:
    """Marcas e chaves de loja das unidades AUTORIZADAS (para filtrar regras de exclusão de alertas)."""
    rt = _need_runtime()
    scope = request_scope(request)
    reg = rt.registry()
    brands, stores = set(), set()
    for uid in scope.active_units():
        unit = reg.unit(uid)
        if unit is None:
            continue
        brands.add(unit.marca if unit.marca in valid_brands else identify_brand(unit.nome_operacional))
        stores.add(store_key(unit.nome_operacional))
    return {"brands": brands, "stores": stores}


def apply_refresh(request: Request, response: Response) -> None:
    token = getattr(request.state, "v2_refreshed", None)
    if token:
        rt = runtime.get_runtime()
        if rt:
            _set_session_cookie(rt, response, token)


# ------------------------------------------------------------------ serviço (tokens fixos p/ automações)
SERVICE_ROUTES = (
    ("GET", "/api/data"), ("GET", "/api/data/summary"), ("POST", "/api/data/upload"),
    ("POST", "/api/data/summary/upload"),
)
SERVICE_PREFIXES = (("GET", "/api/data/catalog-chunk/"), ("POST", "/api/data/catalog-chunk/"),
                    ("DELETE", "/api/data/catalog-chunk/"))


def service_identity(request: Request) -> bool:
    """Identidade de serviço (sincronizações automáticas): `Authorization: Bearer <token>` comparado por SHA-256
    em tempo constante, SOMENTE nas rotas listadas. Sem variável configurada, nunca autentica."""
    if not runtime.enabled():
        return False
    expected = runtime.settings().service_token_sha256
    header = request.headers.get("authorization", "")
    if not expected or len(expected) != 64 or not header.lower().startswith("bearer "):
        return False
    supplied = hashlib.sha256(header[7:].strip().encode("utf-8")).hexdigest()
    if not hmac.compare_digest(supplied, expected):
        return False
    method, path = request.method.upper(), request.url.path
    return (method, path) in SERVICE_ROUTES or any(method == m and path.startswith(p) for m, p in SERVICE_PREFIXES)


# ------------------------------------------------------------------ modelos
class LoginBody(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class ForgotBody(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)


class ResetBody(BaseModel):
    token: str = Field(min_length=10, max_length=2000)
    newPassword: str = Field(min_length=1, max_length=256)


class ChangePasswordBody(BaseModel):
    currentPassword: str | None = Field(default=None, max_length=256)
    newPassword: str = Field(min_length=1, max_length=256)


class SelectUnitBody(BaseModel):
    unitId: int


class CreateUserBody(BaseModel):
    username: str = Field(max_length=60)
    email: str | None = Field(default=None, max_length=320)
    nome: str | None = Field(default=None, max_length=120)
    role: str = Field(max_length=32)
    unitIds: list[int] = Field(default_factory=list, max_length=500)


class UpdateUserBody(BaseModel):
    role: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=320)
    nome: str | None = Field(default=None, max_length=120)
    telefone: str | None = Field(default=None, max_length=40)


class UnitsBody(BaseModel):
    unitIds: list[int] = Field(max_length=500)


class PermissionsBody(BaseModel):
    grant: list[str] = Field(default_factory=list, max_length=100)
    deny: list[str] = Field(default_factory=list, max_length=100)


# ------------------------------------------------------------------ rotas públicas
@router.get("/auth/config")
async def auth_config() -> dict:
    s = runtime.settings()
    rt = runtime.get_runtime(mailer=_default_mailer()) if s.enabled else None
    return {"enabled": bool(rt), "configured": bool(s.enabled), "legacyLogin": True}


@router.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict:
    rt = _need_runtime()
    if not _origin_ok(request):
        raise HTTPException(403, "Origem não autorizada.")
    try:
        token, session = rt.auth.login(body.identifier, body.password, ip=client_ip(request))
    except Exception as exc:
        raise _problem(exc) from None
    _set_session_cookie(rt, response, token)
    response.delete_cookie(unit_cookie_name(rt), path="/", samesite="strict", secure=rt.settings.cookie_secure)
    return _me(rt, session, request=None, full=not session.must_change_password)


@router.post("/auth/forgot", status_code=202)
async def forgot(body: ForgotBody, request: Request) -> dict:
    rt = _need_runtime()
    if not _origin_ok(request):
        raise HTTPException(403, "Origem não autorizada.")
    try:
        user, token = rt.auth.request_reset(body.identifier, ip=client_ip(request))
        if user and token and user.get("email") and rt.mailer:
            base = rt.settings.public_url or f"{request.url.scheme}://{request.headers.get('host', '')}"
            link = f"{base}/redefinir-senha?token={token}"
            rt.mailer(user["email"], "Redefinição de senha — Portal Ital in House",
                      "Recebemos um pedido para redefinir sua senha.\n\n"
                      f"Acesse o link (válido por 30 minutos, uso único):\n{link}\n\n"
                      "Se você não pediu, ignore esta mensagem.")
    except (StateUnavailable, DatabaseUnavailable):
        pass                                           # resposta continua igual (sem enumeração/indisponibilidade)
    except Exception:
        pass
    return {"message": "Se a conta existir, enviaremos as instruções por e-mail."}


@router.get("/auth/reset/check")
async def reset_check(token: str, request: Request) -> dict:
    rt = _need_runtime()
    try:
        return {"valid": rt.auth.check_reset_token(token)}
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/auth/reset")
async def reset_confirm(body: ResetBody, request: Request) -> dict:
    rt = _need_runtime()
    if not _origin_ok(request):
        raise HTTPException(403, "Origem não autorizada.")
    try:
        rt.auth.confirm_reset(body.token, body.newPassword)
    except WeakPassword as exc:
        raise HTTPException(422, {"message": "Senha não atende aos requisitos.", "problems": exc.problems}) from None
    except Exception as exc:
        raise _problem(exc) from None
    return {"ok": True}


# ------------------------------------------------------------------ sessão
def _me(rt, session: Session, request: Request | None, *, full: bool = True) -> dict:
    base = {
        "authenticated": True,
        "mustChangePassword": session.must_change_password,
        "csrfToken": session.csrf,
        "user": {"id": session.user["id"], "username": session.user.get("username"),
                 "nome": session.user.get("nome_completo"), "email": session.user.get("email"), "role": session.role},
    }
    if not full or session.must_change_password:
        return base
    ctx = rt.ctx()
    reg = ctx.registry
    scope = rt.scope(session.user, selected_unit(request, rt) if request is not None else None)
    perms = sorted(effective_permissions(session.user, None, ctx))
    units = []
    for uid in sorted(scope.unit_ids if not scope.network_wide else reg.valid_ids):
        u = reg.unit(uid)
        if u is not None:
            units.append({"id": uid, "name": u.nome_operacional, "brand": u.marca,
                          "permissions": sorted(effective_permissions(session.user, uid, ctx))})
    base.update({
        "legacyRole": "admin" if session.role in ADMIN_LEGACY_ROLES else "franchise",
        "networkWide": scope.network_wide,
        "permissions": perms,
        "units": units,
        "selectedUnitId": scope.selected_unit,
        "pendingUnits": len(scope.pending_units),
        "canManageUsers": "usuarios.gerenciar_todos" in perms or any(
            "usuarios.gerenciar" in effective_permissions(session.user, u, ctx) for u in scope.unit_ids),
        "canViewFinancial": scope.network_financial or bool(scope.financial_units),
    })
    return base


@router.get("/me")
async def me(request: Request, response: Response) -> dict:
    rt = _need_runtime()
    session = authenticate_request(request, allow_first_login=True)
    apply_refresh(request, response)
    try:
        return _me(rt, session, request)
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/auth/logout")
async def logout(request: Request, response: Response) -> dict:
    rt = _need_runtime()
    session = authenticate_request(request, allow_first_login=True)
    try:
        rt.auth.logout(session)
    except Exception as exc:
        raise _problem(exc) from None
    _clear_cookies(rt, response)
    return {"authenticated": False}


@router.post("/auth/logout-all")
async def logout_all(request: Request, response: Response) -> dict:
    rt = _need_runtime()
    session = authenticate_request(request, allow_first_login=True)
    try:
        rt.auth.logout_all(session.user["id"])
    except Exception as exc:
        raise _problem(exc) from None
    _clear_cookies(rt, response)
    return {"authenticated": False}


@router.post("/auth/change-password")
async def change_password(body: ChangePasswordBody, request: Request, response: Response) -> dict:
    rt = _need_runtime()
    session = authenticate_request(request, allow_first_login=True)
    try:
        token, fresh = rt.auth.change_password(session, body.currentPassword, body.newPassword)
    except WeakPassword as exc:
        raise HTTPException(422, {"message": "Senha não atende aos requisitos.", "problems": exc.problems}) from None
    except Exception as exc:
        raise _problem(exc) from None
    _set_session_cookie(rt, response, token)
    request.state.v2_session = None
    return _me(rt, fresh, None)


@router.post("/unit/select")
async def select_unit(body: SelectUnitBody, request: Request, response: Response) -> dict:
    rt = _need_runtime()
    session = authenticate_request(request)
    try:
        scope = rt.scope(session.user)
    except Exception as exc:
        raise _problem(exc) from None
    if body.unitId not in scope.unit_ids:                 # ID fora do escopo: resposta idêntica a "inexistente"
        raise HTTPException(403, "Unidade não autorizada.")
    sig = hmac.new(rt.signer._subkey("unit"), str(body.unitId).encode(), hashlib.sha256).hexdigest()[:32]
    response.set_cookie(unit_cookie_name(rt), f"{body.unitId}.{sig}", max_age=SESSION_MAX_AGE, httponly=True,
                        secure=rt.settings.cookie_secure, samesite="strict", path="/")
    return {"selectedUnitId": body.unitId}


# ------------------------------------------------------------------ administração
def _admin(request: Request) -> tuple["runtime.AuthRuntime", Session, AdminService]:
    rt = _need_runtime()
    session = authenticate_request(request)
    return rt, session, AdminService(rt)


@router.get("/admin/users")
async def admin_overview(request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        return svc.overview(session)
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/admin/users", status_code=201)
async def admin_create(body: CreateUserBody, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        created = svc.create_user(session, body.model_dump())
        return view_user(created, rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.patch("/admin/users/{user_id}")
async def admin_update(user_id: int, body: UpdateUserBody, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        row = svc.update_user(session, user_id, body.model_dump(exclude_unset=True))
        return view_user(row, rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.put("/admin/users/{user_id}/units")
async def admin_units(user_id: int, body: UnitsBody, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        row = svc.set_units(session, user_id, body.unitIds)
        return view_user(row, rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/admin/users/{user_id}/suspend")
async def admin_suspend(user_id: int, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        return view_user(svc.set_active(session, user_id, False), rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/admin/users/{user_id}/reactivate")
async def admin_reactivate(user_id: int, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        return view_user(svc.set_active(session, user_id, True), rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.put("/admin/users/{user_id}/permissions")
async def admin_permissions(user_id: int, body: PermissionsBody, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        return view_user(svc.set_permissions(session, user_id, body.grant, body.deny), rt, unit_names=svc._unit_names())
    except Exception as exc:
        raise _problem(exc) from None


@router.post("/admin/users/{user_id}/reset-link")
async def admin_reset_link(user_id: int, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        link = svc.issue_reset_link(session, user_id)
    except Exception as exc:
        raise _problem(exc) from None
    base = rt.settings.public_url or f"{request.url.scheme}://{request.headers.get('host', '')}"
    return {"url": f"{base}{link['path']}", "expiresInMinutes": link["expiresInMinutes"]}


@router.post("/admin/users/{user_id}/revoke-sessions")
async def admin_revoke(user_id: int, request: Request) -> dict:
    rt, session, svc = _admin(request)
    try:
        svc.revoke_sessions(session, user_id)
    except Exception as exc:
        raise _problem(exc) from None
    return {"ok": True}


@router.get("/admin/audit")
async def admin_audit(request: Request, limit: int = 200) -> dict:
    rt, session, svc = _admin(request)
    try:
        return {"events": svc.audit_log(session, limit)}
    except Exception as exc:
        raise _problem(exc) from None
