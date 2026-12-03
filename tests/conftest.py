"""Isolamento global dos testes.

Alguns módulos (`backend/main.py`, `scripts/migrate_catalog_chunks.py`, `scripts/sync_postgres_pausados.py`)
chamam `load_dotenv` ao serem importados. Se a máquina tiver credenciais reais do iFood num `.env`, elas passam a
valer dentro do processo de teste e fazem testes que esperam "iFood não configurado" falharem (ou, pior, deixariam
um teste chegar perto de uma credencial real).

Este fixture remove todas as variáveis `IFOOD_*` antes de cada teste. Cada teste que precisa delas as define com
`monkeypatch.setenv`, e o `monkeypatch` as desfaz no fim. Nenhum teste automatizado fala com o iFood real.
"""
import os

import pytest


@pytest.fixture(autouse=True)
def _sem_credenciais_ifood_reais(monkeypatch):
    for nome in [n for n in os.environ if n.upper().startswith("IFOOD_")]:
        monkeypatch.delenv(nome, raising=False)
    yield
