"""Aggregates v1 route modules."""

from fastapi import APIRouter

from src.api.v1.endpoints import items, users

api_router = APIRouter()
api_router.include_router(items.router)
api_router.include_router(users.router)
