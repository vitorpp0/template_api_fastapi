"""Shared FastAPI dependencies (e.g., DB session, current user)."""

from collections.abc import Generator
from typing import Any


def get_db() -> Generator[Any, None, None]:
    """Yield a database session."""
    yield None


def get_current_user() -> Any:
    """Resolve and return the currently authenticated user."""
    return None
