"""Thread concurrency mutex (anti-double-texting) and durable Postgres/SQLite checkpointer."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class ThreadConcurrencyError(RuntimeError):
    """Raised when a second concurrent request hits an already-active tenant thread."""


class ThreadMutexRegistry:
    """Per-thread lock guard preventing concurrent double-texting races."""

    def __init__(self) -> None:
        self._active_threads: set[str] = set()
        self._guard = asyncio.Lock()

    @asynccontextmanager
    async def acquire(self, thread_id: str) -> AsyncIterator[None]:
        async with self._guard:
            if thread_id in self._active_threads:
                raise ThreadConcurrencyError(
                    f"Thread '{thread_id}' already has an active run in progress (double-texting blocked)"
                )
            self._active_threads.add(thread_id)
        try:
            yield
        finally:
            async with self._guard:
                self._active_threads.discard(thread_id)


def postgres_pool_kwargs() -> dict[str, object]:
    """Production psycopg_pool kwargs required for AsyncPostgresSaver behind PgBouncer."""
    return {
        "autocommit": True,
        "prepare_threshold": 0,
    }


@asynccontextmanager
async def sqlite_checkpointer_lifespan(db_path: Path) -> AsyncIterator[AsyncSqliteSaver]:
    """Open durable AsyncSqliteSaver across FastAPI lifespan."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
        yield saver


@asynccontextmanager
async def checkpointer_lifespan(
    *,
    sqlite_path: Path,
    database_url: str | None = None,
) -> AsyncIterator[Any]:
    """Use AsyncPostgresSaver (psycopg_pool) when DATABASE_URL is configured; else AsyncSqliteSaver."""
    if database_url:
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            from psycopg.rows import dict_row
            from psycopg_pool import AsyncConnectionPool

            async with AsyncConnectionPool(
                conninfo=database_url,
                min_size=2,
                max_size=10,
                kwargs={**postgres_pool_kwargs(), "row_factory": dict_row},
            ) as pool:
                saver = AsyncPostgresSaver(pool)
                await saver.setup()
                yield saver
                return
        except ImportError:
            pass

    async with sqlite_checkpointer_lifespan(sqlite_path) as saver:
        yield saver
