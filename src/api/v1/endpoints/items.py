"""Item endpoints."""

from fastapi import APIRouter

router = APIRouter(prefix="/items", tags=["items"])


@router.get("/")
async def list_items() -> list[dict]:
    """List items."""
    return []
