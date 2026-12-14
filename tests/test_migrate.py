from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import settings
from scripts import migrate


@pytest.mark.asyncio
async def test_run_migrations_applies_domain_migration_and_backfill(monkeypatch):
    monkeypatch.setattr(settings, "VECTOR_TABLE_NAME", "medical_documents")

    connection = MagicMock()
    connection.execute = AsyncMock()
    connection_context = MagicMock()
    connection_context.__aenter__ = AsyncMock(return_value=connection)
    connection_context.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = connection_context
    close_mock = AsyncMock()
    monkeypatch.setattr(migrate, "get_db_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(migrate, "close_db_pool", close_mock)

    await migrate.run_migrations(backfill_domain="medical")

    assert "CREATE TABLE IF NOT EXISTS chat_turns" in (
        connection.execute.await_args_list[0].args[0]
    )
    migration_sql = connection.execute.await_args_list[1].args[0]
    assert "to_regclass('medical_documents')" in migration_sql
    assert (
        "ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT ''default''"
        in migration_sql
    )
    assert "idx_medical_documents_domain ON medical_documents (domain)" in migration_sql
    assert connection.execute.await_args_list[2].args == (
        "UPDATE medical_documents SET domain = $1;",
        "medical",
    )
    close_mock.assert_awaited_once()


def test_parse_args_accepts_backfill_domain():
    args = migrate.parse_args(["--backfill-domain", "liturgy"])

    assert args.backfill_domain == "liturgy"
