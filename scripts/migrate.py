import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.db.pgvector_store import close_db_pool, get_db_pool


async def run_migrations() -> None:
    migration_path = PROJECT_ROOT / "migrations" / "001_chat_history.sql"
    migration_sql = migration_path.read_text(encoding="utf-8")

    try:
        pool = await get_db_pool()
        async with pool.acquire() as connection:
            await connection.execute(migration_sql)
    finally:
        await close_db_pool()


if __name__ == "__main__":
    asyncio.run(run_migrations())
