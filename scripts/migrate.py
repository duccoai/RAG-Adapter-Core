import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import settings, validate_sql_identifier
from app.db.pgvector_store import close_db_pool, get_db_pool


async def run_migrations(backfill_domain: str | None = None) -> None:
    table_name = validate_sql_identifier(settings.vector_table_name)
    domain_index = validate_sql_identifier(f"idx_{table_name}_domain")
    try:
        pool = await get_db_pool()
        async with pool.acquire() as connection:
            for migration_name in (
                "001_chat_history.sql",
                "002_domain_column.sql",
            ):
                migration_path = PROJECT_ROOT / "migrations" / migration_name
                migration_sql = migration_path.read_text(encoding="utf-8")
                if migration_name == "002_domain_column.sql":
                    migration_sql = migration_sql.format(
                        table_name=table_name,
                        domain_index=domain_index,
                    )
                await connection.execute(migration_sql)
            if backfill_domain is not None:
                await connection.execute(
                    f"UPDATE {table_name} SET domain = $1;",
                    backfill_domain,
                )
    finally:
        await close_db_pool()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply database migrations.")
    parser.add_argument(
        "--backfill-domain",
        metavar="NAME",
        help="Assign this domain name to every existing vector row.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    asyncio.run(run_migrations(backfill_domain=args.backfill_domain))
