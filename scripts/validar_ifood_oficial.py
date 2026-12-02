#!/usr/bin/env python3
"""Valida a integração OFICIAL do iFood (SOMENTE LEITURA) com as credenciais do seu ambiente.

Nenhuma credencial fica neste arquivo: IFOOD_CLIENT_ID / IFOOD_CLIENT_SECRET vêm do .env.local (ignorado pelo Git)
ou do ambiente. Nada é gravado no iFood nem no banco. Tokens e segredos nunca são impressos.

    python scripts/validar_ifood_oficial.py                       # token + lojas + catálogo da loja de teste
    python scripts/validar_ifood_oficial.py --merchant-id <uuid>  # escolhe a loja
    python scripts/validar_ifood_oficial.py --shape               # mostra só a ESTRUTURA (chaves/tipos) das respostas reais
    python scripts/validar_ifood_oficial.py --json saida.json     # salva o catálogo normalizado (dados da loja de teste)

Use IFOOD_ALLOWED_MERCHANT_IDS (ou IFOOD_TEST_MERCHANT_ID) para travar as consultas à loja de teste.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env.local")

from backend.ifood_api.config import IFoodConfigError  # noqa: E402
from backend.ifood_api.errors import IFoodError  # noqa: E402
from backend.ifood_api.runtime import IFoodRuntime, get_runtime  # noqa: E402

# Valores que podem aparecer no --shape (enumerações de negócio; nunca nomes, preços, IDs ou segredos).
SAFE_VALUE_KEYS = {"status", "catalogContext", "context", "type", "template", "state", "operation", "restrictions", "code"}


def shape(value, key: str = "", depth: int = 0):
    if depth > 6:
        return "..."
    if isinstance(value, dict):
        return {k: shape(v, k, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        if not value:
            return []
        if all(isinstance(v, str) for v in value) and key in SAFE_VALUE_KEYS:
            return sorted(set(value))[:15]
        return [shape(value[0], key, depth + 1), f"({len(value)} itens)"]
    if isinstance(value, str) and key in SAFE_VALUE_KEYS:
        return value
    return type(value).__name__


def say(text: str = "") -> None:
    print(text, flush=True)


async def validate(args) -> int:
    try:
        rt: IFoodRuntime = get_runtime()
    except IFoodError as error:
        say(f"Configuração inválida: {error.message}")
        return 2
    s = rt.settings
    say("== 1. Configuração (sem valores) ==")
    say(f"  credenciais presentes: {s.configured} | host: {s.base_url} | lojas liberadas: {len(s.allowed_merchants) or 'qualquer autorizada'}")
    if not s.configured:
        say("  Defina IFOOD_CLIENT_ID e IFOOD_CLIENT_SECRET no .env.local.")
        return 2
    try:
        say("\n== 2. Autenticação (client_credentials) ==")
        info = await rt.reader.check_connection(force=True)
        say(f"  OK. Token emitido, expira em {info['expiresIn']}s (valor nunca exibido).")
        cached = await rt.reader.check_connection()
        say(f"  Reuso em cache: {'OK' if cached['tokenRequests'] == info['tokenRequests'] else 'FALHOU (pediu novo token)'}")

        say("\n== 3. Lojas autorizadas (Merchant) ==")
        merchants = await rt.reader.list_merchants()
        for m in merchants:
            say(f"  - {m['name']} ({m['id']})")
        if not merchants:
            say("  Nenhuma loja autorizada ao aplicativo.")
            return 1
        merchant_id = args.merchant_id or (sorted(s.allowed_merchants)[0] if s.allowed_merchants else merchants[0]["id"])
        merchant = next((m for m in merchants if m["id"] == merchant_id), {"name": merchant_id})
        say(f"\n  Loja usada nos próximos passos: {merchant['name']} ({merchant_id})")

        say("\n== 4. Situação da loja ==")
        overview = await rt.reader.merchant_overview(merchant_id)
        say(f"  interrupções: {len(overview['interruptions'])} | avisos: {overview['warnings'] or 'nenhum'}")
        if args.shape:
            say("  estrutura /status: " + json.dumps(shape(overview.get("status")), ensure_ascii=False))
            say("  estrutura /interruptions: " + json.dumps(shape(overview.get("interruptions")), ensure_ascii=False))

        say("\n== 5. Catálogo, produtos, complementos e disponibilidade (Catalog v2) ==")
        catalogs = await rt.reader.list_catalogs(merchant_id)
        say(f"  catálogos: {len(catalogs)}")
        if args.shape:
            say("  estrutura /catalogs: " + json.dumps(shape(catalogs), ensure_ascii=False))
        snap = await rt.reader.catalog_snapshot(merchant_id, refresh=True)
        sm = snap["summary"]
        say(f"  catálogo {snap['catalog']['catalogId']} | categorias: {sm['categories']} | itens: {sm['items']} | indisponíveis: {sm['unavailableItems']}")
        say(f"  por tipo: {sm['byAvailability']} | complementos pausados: {sm['pausedOptions']} | divergência entre canais: {sm['itemsWithChannelDivergence']}")
        for w in snap["warnings"]:
            say(f"  AVISO: {w}")
        for item in [i for i in snap["items"] if i["availability"] != "available"][:15]:
            codes = ",".join(r["code"] for r in item["reasons"]) or "-"
            say(f"    [{item['availability']}] {item['name'] or item['productId']} ({item['categoryName']}) -> {codes}")
        if args.shape:
            cid = snap["catalog"]["catalogId"]
            base = f"/catalog/v2.0/merchants/{rt.api.seg(merchant_id)}"
            raw = await rt.api.get(f"{base}/catalogs/{rt.api.seg(cid)}/categories", label="shape:categories", params={"include_items": "true"})
            say("  estrutura /categories?include_items=true: " + json.dumps(shape(raw), ensure_ascii=False))
            for name, path in (("unsellableItems", f"{base}/catalogs/{rt.api.seg(cid)}/unsellableItems"), ("products", f"{base}/products")):
                try:
                    say(f"  estrutura /{name}: " + json.dumps(shape(await rt.api.get(path, label=f"shape:{name}")), ensure_ascii=False))
                except IFoodError as error:
                    say(f"  /{name}: {error.kind} ({error.upstream_status})")
        if args.json:
            Path(args.json).write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
            say(f"\n  Catálogo normalizado salvo em {args.json}")
        say("\nConcluído (somente leitura).")
        return 0
    except IFoodError as error:
        say(f"\nFalhou [{error.kind}] (HTTP iFood: {error.upstream_status}): {error.message}")
        if error.retry_after:
            say(f"  Tente novamente em ~{int(error.retry_after)}s.")
        return 1
    finally:
        await rt.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--merchant-id")
    parser.add_argument("--shape", action="store_true", help="imprime só a estrutura (chaves/tipos) das respostas reais")
    parser.add_argument("--json", help="salva o catálogo normalizado neste arquivo (use uma pasta ignorada pelo Git, ex.: data/staging)")
    args = parser.parse_args()
    try:
        return asyncio.run(validate(args))
    except IFoodConfigError as error:
        print(f"Configuração inválida: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
