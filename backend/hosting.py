"""Detecção do ambiente de hospedagem — único módulo do backend que lê variáveis definidas pela PLATAFORMA
(`VERCEL`, `AWS_LAMBDA_FUNCTION_NAME`). O restante do código pergunta a este módulo e não depende de onde roda.

Variáveis de configuração próprias do projeto (válidas em qualquer hospedagem):
  * `NODE_ENV=production`  — produção (cookies `Secure`; documentação da API desligada);
  * `APP_COOKIE_SECURE=1`  — força `Secure` nos cookies de sessão mesmo sem `NODE_ENV=production`;
  * `APP_EPHEMERAL_FS=1`   — o processo não tem disco persistente (contêiner/serverless fora da Vercel e da Lambda).

AWS: defina `NODE_ENV=production` (ou `APP_COOKIE_SECURE=1`) no serviço; sem isso os cookies de sessão do login
atual perdem o atributo `Secure`, porque a variável `VERCEL` deixa de existir.
"""
from __future__ import annotations

import os


def _flag(name: str) -> bool:
    return bool(os.getenv(name, "").strip())


def is_ephemeral_runtime() -> bool:
    """True quando o processo roda sem disco persistente (serverless/contêiner): nesse caso NÃO se pode cair no
    fallback de arquivo local para guardar dados."""
    return any(_flag(name) for name in ("VERCEL", "AWS_LAMBDA_FUNCTION_NAME", "APP_EPHEMERAL_FS"))


def secure_cookies() -> bool:
    """Marca os cookies de sessão como `Secure` (só trafegam por HTTPS)."""
    return os.getenv("NODE_ENV") == "production" or _flag("APP_COOKIE_SECURE") or _flag("VERCEL")
