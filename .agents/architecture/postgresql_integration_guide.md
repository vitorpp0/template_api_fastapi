# PostgreSQL Integration Guide

This guide defines the mandatory conventions and implementation patterns for integrating **PostgreSQL** into this FastAPI architecture. All PostgreSQL database access in this project **must** be implemented using **[psycopg3](https://www.psycopg.org/psycopg3/docs/)** (`psycopg` and `psycopg_pool`).

---

## 1. Directory Layout

All PostgreSQL-specific connection management and repository implementations live under `app/repositories/postgres/`:

```text
app/
├── main.py                      # Initializes and closes the psycopg3 pool in lifespan
├── core/
│   ├── config.py                # Provides PostgreSQL connection settings
│   └── exceptions.py            # Custom domain/database exceptions
├── api/
│   └── deps.py                  # Checks out a connection per request from the pool
└── repositories/
    └── postgres/
        ├── connpool.py          # AsyncConnectionPool creation and shutdown helpers
        └── repo_projects.py     # Table-focused repository (CRepoProjects) and its DTOs (DC*)
```

---

## 2. Connection Pool Setup (`app/repositories/postgres/connpool.py`)

Create `app/repositories/postgres/connpool.py` to manage the `psycopg3` asynchronous connection pool (`AsyncConnectionPool`). Never share a single `AsyncConnection` across concurrent HTTP handlers; each request must check out its own connection from the pool.

```python
from psycopg_pool import AsyncConnectionPool


async def create_postgres_pool(
    conninfo: str,
    min_size: int = 2,
    max_size: int = 10,
) -> AsyncConnectionPool:
    """Create and explicitly open the psycopg3 async connection pool."""
    pool = AsyncConnectionPool(
        conninfo=conninfo,
        min_size=min_size,
        max_size=max_size,
        open=False,
    )
    await pool.open()
    return pool


async def close_postgres_pool(pool: AsyncConnectionPool | None) -> None:
    """Gracefully close the psycopg3 async connection pool."""
    if pool is not None:
        await pool.close()
```

---

## 3. FastAPI Lifespan & Per-Request Checkout

### Registering the Pool in `app/main.py`

Open the pool on application startup inside `lifespan`, attach it to `app.state.pg_pool`, and close it on shutdown:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import get_settings
from app.repositories.postgres.connpool import (
    close_postgres_pool,
    create_postgres_pool,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.pg_pool = await create_postgres_pool(settings.postgres_url, settings.postgres_min_conn, settings.postgres_max_conn)
    try:
        yield
    finally:
        await close_postgres_pool(app.state.pg_pool)


app = FastAPI(lifespan=lifespan)
```

If settings fields are missing from settings, add them to settings using as .env variables to get from the files the following:

POSTGRES_URL=>settings.postgres_url
POSTGRES_MIN_CONN=>settings.postgres_min_conn
POSTGRES_MAX_CONN=>settings.postgres_max_conn

### Checking Out a Connection in `app/api/deps.py`

Provide a dependency that borrows a connection from `app.state.pg_pool` for the duration of a single HTTP request and guarantees it is returned to the pool when finished:

```python
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool


def get_pg_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.pg_pool


async def get_pg_conn(
    pool: Annotated[AsyncConnectionPool, Depends(get_pg_pool)],
) -> AsyncIterator[AsyncConnection]:
    async with pool.connection() as conn:
        yield conn


PgConn = Annotated[AsyncConnection, Depends(get_pg_conn)]
```

---

## 4. Repository Naming & Table Ownership Rules

Create one repository module per **primary PostgreSQL table** inside `app/repositories/postgres/`:

* **Module naming:** `repo_<table_subject>.py` (e.g., `repo_projects.py`, `repo_users.py`).
* **Class naming:** `CRepo<PascalCaseSubject>` (e.g., `CRepoProjects`, `CRepoUsers`).
* **Constructor signature:** Every `CRepo*` class must accept an `AsyncConnection` instance in `__init__` (`self._conn = conn`).

### Resolving Multi-Table / JOIN Queries

When a feature or endpoint requires joining multiple tables, place the query in the repository of the table that owns the **primary/important domain data**:

> **Agent Decision Rule:** Suppose a user asks for an endpoint returning the relationship between `t_users` and `t_projects`. Ask the user which table holds the primary data for this use case. If the user confirms `t_projects` is the main subject, implement the query inside `app/repositories/postgres/repo_projects.py` on class `CRepoProjects`.

---

## 5. DTO Conventions (`@dataclass` named `DC*`)

Every repository method must return strongly typed Python `@dataclass` Data Transfer Objects (or `None` / `list[DC...]`) instead of raw dictionaries or database tuples.

1. **Naming Convention:** Prefix every DTO class with `DC` followed by a clear description of what the data represents: `DC<WhatTheDataIsFor>` (e.g., `DCProjectWithOwner`, `DCProjectSummary`).
2. **Co-location:** Every `DC*` dataclass returned by a repository **must be defined inside that same `repo_*.py` module** so any developer or agent inspecting the repository immediately sees both the SQL query and its exact output contract.
3. **Clarification & Documentation Rule for Agents:**
   * If you are unsure which columns or fields a query should return, **stop and ask the user** what data should be returned and why before writing the query or DTO.
   * Always write a succinct docstring on both the `DC*` dataclass and the repository method explaining what the data represents and why it exists so future agents and developers understand its purpose without reverse-engineering the SQL.

---

## 6. Query Execution, Cursor Lifecycle & Error Handling

Every query method inside a `CRepo*` class must follow strict resource and transaction hygiene:

1. **Cursor with `dict_row`:** Explicitly create the cursor using `row_factory=dict_row` (returning rows as `dict[str, Any]`) inside a `try ... except ... finally` structure.
2. **Parameterized SQL:** Always pass query arguments via `%s` placeholders—never interpolate strings directly into SQL.
3. **Failure Handling (`except`):**
   * Roll back the active transaction (`await self._conn.rollback()`).
   * Close/release the connection (`await self._conn.close()`) so broken or aborted connection state is never leaked and pool capacity is freed for other workers.
   * Raise a descriptive custom domain/repository exception (e.g., `DatabaseQueryError`) containing clear context so upper layers (`api/`) can translate it into a meaningful HTTP error response.
4. **Cleanup & Commit (`finally`):**
   * Always ensure the cursor is closed (`if cur is not None and not cur.closed: await cur.close()`).
   * When execution succeeded without error, commit the transaction (`await self._conn.commit()`) so changes are persisted and locks are released.

### Complete Reference Implementation (`app/repositories/postgres/repo_projects.py`)

```python
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection, Error as PsycopgError
from psycopg.rows import dict_row

from app.core.exceptions import DatabaseQueryError


@dataclass(frozen=True)
class DCProjectWithOwner:
    """Represents a project record enriched with its owner's identity from t_users."""

    project_id: int
    project_name: str
    status: str
    owner_id: int
    owner_name: str
    owner_email: str


class CRepoProjects:
    """Repository encapsulating PostgreSQL queries centered on the t_projects table."""

    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn

    async def list_projects_with_owner(self, owner_id: int) -> list[DCProjectWithOwner]:
        """Fetch all projects belonging to an owner joined with user details from t_users."""
        query = """
            SELECT
                p.id AS project_id,
                p.name AS project_name,
                p.status,
                u.id AS owner_id,
                u.name AS owner_name,
                u.email AS owner_email
            FROM t_projects AS p
            INNER JOIN t_users AS u ON u.id = p.owner_id
            WHERE p.owner_id = %s
            ORDER BY p.id DESC
        """
        cur = None
        succeeded = False
        try:
            cur = self._conn.cursor(row_factory=dict_row)
            await cur.execute(query, (owner_id,))
            rows: list[dict[str, Any]] = await cur.fetchall()
            result = [DCProjectWithOwner(**row) for row in rows]
            succeeded = True
            return result
        except PsycopgError as exc:
            await self._conn.rollback()
            await self._conn.close()
            raise DatabaseQueryError(
                f"Failed to fetch projects with owner for owner_id={owner_id}: {exc}"
            ) from exc
        except Exception as exc:
            await self._conn.rollback()
            await self._conn.close()
            raise DatabaseQueryError(
                f"Unexpected error mapping project records for owner_id={owner_id}: {exc}"
            ) from exc
        finally:
            if cur is not None and not cur.closed:
                await cur.close()
            if succeeded and not self._conn.closed:
                await self._conn.commit()
```

---

## 7. Unit Testing Repositories (`FakeCursor` & `FakePool`)

Repository unit tests verify data access logic in isolation without requiring a live PostgreSQL instance. For broader testing conventions across services and endpoints, see the [Unit Testing Guide](./unit_testing.md).

### Mandatory Verification Criteria

Every repository unit test **must** verify two things:

1. **Query Execution & Transaction Behavior:** The expected SQL statement and parameter tuple were passed to the cursor, `dict_row` was configured, `commit()` and `cursor.close()` ran on success, and `rollback()` + `conn.close()` + `DatabaseQueryError` occurred on failure.
2. **Dataclass (`DC*`) Construction:** The returned objects are valid instances of the expected `DC*` dataclass with every field mapped accurately from the row dictionary (and schema mismatches raise errors as expected).

### Implementing `FakeCursor`, `FakeConnection`, and `FakePool`

```python
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg.rows import dict_row
import pytest

from app.core.exceptions import DatabaseQueryError
from app.repositories.postgres.repo_projects import (
    CRepoProjects,
    DCProjectWithOwner,
)


class FakeCursor:
    """In-memory test double mimicking a psycopg3 async cursor."""

    def __init__(
        self,
        *,
        fetchone_result: dict[str, Any] | None = None,
        fetchall_result: list[dict[str, Any]] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self._fetchone_result = fetchone_result
        self._fetchall_result = fetchall_result if fetchall_result is not None else []
        self._fail_with = fail_with
        self.closed = False
        self.executed: list[tuple[str, tuple[Any, ...] | None]] = []

    async def execute(self, query: str, params: tuple[Any, ...] | None = None) -> None:
        if self._fail_with is not None:
            raise self._fail_with
        self.executed.append((query, params))

    async def fetchone(self) -> dict[str, Any] | None:
        return self._fetchone_result

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._fetchall_result

    async def close(self) -> None:
        self.closed = True


class FakeConnection:
    """In-memory test double mimicking a psycopg3 AsyncConnection."""

    def __init__(self, cursor: FakeCursor) -> None:
        self._cursor = cursor
        self.row_factory: Any = None
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self, *, row_factory: Any = None) -> FakeCursor:
        self.row_factory = row_factory
        return self._cursor

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True

    async def close(self) -> None:
        self.closed = True


class FakePool:
    """In-memory test double mimicking psycopg_pool.AsyncConnectionPool."""

    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[FakeConnection]:
        yield self._conn
```

### Example Repository Unit Tests

```python
async def test_list_projects_with_owner_maps_dataclass_and_commits():
    sample_rows = [
        {
            "project_id": 42,
            "project_name": "Apollo",
            "status": "active",
            "owner_id": 7,
            "owner_name": "Ada Lovelace",
            "owner_email": "ada@example.com",
        }
    ]
    fake_cursor = FakeCursor(fetchall_result=sample_rows)
    fake_conn = FakeConnection(fake_cursor)
    repo = CRepoProjects(fake_conn)  # type: ignore[arg-type]

    results = await repo.list_projects_with_owner(owner_id=7)

    # 1. Verify query execution, cursor factory, and transaction commit/close
    assert fake_conn.row_factory is dict_row
    assert len(fake_cursor.executed) == 1
    sql, params = fake_cursor.executed[0]
    assert "FROM t_projects" in sql
    assert "INNER JOIN t_users" in sql
    assert params == (7,)
    assert fake_cursor.closed is True
    assert fake_conn.committed is True
    assert fake_conn.rolled_back is False

    # 2. Verify DC* dataclass instantiation and field mapping
    assert len(results) == 1
    assert isinstance(results[0], DCProjectWithOwner)
    assert results[0] == DCProjectWithOwner(
        project_id=42,
        project_name="Apollo",
        status="active",
        owner_id=7,
        owner_name="Ada Lovelace",
        owner_email="ada@example.com",
    )


async def test_list_projects_with_owner_rolls_back_and_closes_on_error():
    from psycopg import OperationalError

    fake_cursor = FakeCursor(fail_with=OperationalError("connection lost"))
    fake_conn = FakeConnection(fake_cursor)
    repo = CRepoProjects(fake_conn)  # type: ignore[arg-type]

    with pytest.raises(DatabaseQueryError, match="owner_id=7"):
        await repo.list_projects_with_owner(owner_id=7)

    assert fake_conn.rolled_back is True
    assert fake_conn.closed is True
    assert fake_conn.committed is False
    assert fake_cursor.closed is True
```
