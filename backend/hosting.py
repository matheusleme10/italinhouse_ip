"""Detecção do ambiente de hospedagem — único módulo do backend que lê variáveis definidas pela PLATAFORMA
(`VERCEL`, `VERCEL_ENV`, `AWS_LAMBDA_FUNCTION_NAME`). O restante do código pergunta a este módulo e não depende
de onde roda.

Variáveis de configuração próprias do projeto (válidas em qualquer hospedagem):
  * `NODE_ENV=production`  — produção (cookies `Secure`; documentação da API desligada);
  * `APP_COOKIE_SECURE=1`  — força `Secure` nos cookies de sessão mesmo sem `NODE_ENV=production`;
  * `APP_EPHEMERAL_FS=1`   — o processo não tem disco persistente (contêiner/serverless fora da Vercel e da Lambda);
  * `APP_ENV=production|preview|development` — estágio do deploy FORA da Vercel (na Vercel vale `VERCEL_ENV`).

AWS: defina `NODE_ENV=production` (ou `APP_COOKIE_SECURE=1`) no serviço; sem isso os cookies de sessão do login
atual perdem o atributo `Secure`, porque a variável `VERCEL` deixa de existir. Defina também `APP_ENV` em cada
ambiente (ex.: `preview` no staging) para que recursos por estágio (como o armazenamento) nunca se misturem.
"""
from __future__ import annotations

import os

PRODUCTION = "production"
PREVIEW = "preview"
DEVELOPMENT = "development"
_STAGES = {PRODUCTION, PREVIEW, DEVELOPMENT}


def _flag(name: str) -> bool:
    return bool(os.getenv(name, "").strip())


def is_ephemeral_runtime() -> bool:
    """True quando o processo roda sem disco persistente (serverless/contêiner): nesse caso NÃO se pode cair no
    fallback de arquivo local para guardar dados."""
    return any(_flag(name) for name in ("VERCEL", "AWS_LAMBDA_FUNCTION_NAME", "APP_EPHEMERAL_FS"))


def secure_cookies() -> bool:
    """Marca os cookies de sessão como `Secure` (só trafegam por HTTPS)."""
    return os.getenv("NODE_ENV") == "production" or _flag("APP_COOKIE_SECURE") or _flag("VERCEL")


def deployment_stage() -> str:
    """Estágio do deploy: "production", "preview", "development" ou "" (desconhecido — ex.: máquina local).

    Na Vercel, `VERCEL_ENV` é a fonte da verdade e NÃO pode ser sobrescrita por `APP_ENV` (um `APP_ENV=production`
    esquecido em "All Environments" não pode transformar um Preview em produção). `APP_ENV` só vale quando
    `VERCEL_ENV` não existe (AWS, máquina local, testes). Valores desconhecidos viram "" (comportamento legado)."""
    for name in ("VERCEL_ENV", "APP_ENV"):
        value = os.getenv(name, "").strip().lower()
        if value:
            return value if value in _STAGES else ""
    return ""
