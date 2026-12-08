# Architecture Overview

This document defines the architectural conventions, layer boundaries, and extension guidelines for this FastAPI service. It is designed to give developers and coding agents the structural context required to navigate the codebase, add features, and integrate external infrastructure safely.

---

## 1. Architectural Style & Core Principles

This project follows a **Layered (N-Tier) Architecture** combined with the **Repository Pattern**, **Data Transfer Objects (DTOs)**, and **Dependency Injection**.

### Guiding Rules
1. **Strict Downward Dependencies:** Outer layers depend on inner layers, never the reverse (`api` $\rightarrow$ `services` $\rightarrow$ `repositories` / external clients).
2. **Infrastructure Agnosticism in Core Logic:** The `api/` and `services/` layers must remain agnostic of underlying storage engines, message brokers, or caching implementations. SQL queries, collection filters, cache keys, and queue protocols belong exclusively inside `repositories/` (or dedicated infrastructure adapters).
3. **Request-Scoped Resources, App-Scoped Pools:** Shared connection pools, HTTP clients, and broker connections are initialized and torn down during the FastAPI `lifespan` event (`app/main.py`). Individual HTTP requests borrow short-lived connections or sessions via dependency injection (`app/api/deps.py`) and release them upon completion.
4. **Explicit Data Contracts (DTOs):** Typed schemas (`Pydantic` models or `dataclasses`) define the boundary between every layer. Raw dictionaries or database-specific cursor objects must not leak into `services/` or `api/`.
5. **Domain Errors Over HTTP Errors in Lower Layers:** `repositories/` and `services/` raise domain-specific exceptions (e.g., `ResourceNotFoundError`, `ConflictError`). Translation into HTTP status codes occurs at the `api/` layer or via centralized FastAPI exception handlers.

---

## 2. Project Directory Structure

```text
app/
├── main.py                  # FastAPI instance, lifespan hooks, middleware, exception handlers, router mounts
├── core/
│   ├── config.py            # Typed environment settings (pydantic-settings)
│   ├── exceptions.py        # Domain exception definitions
│   └── security.py          # Authentication, password hashing, token verification
├── api/
│   ├── deps.py              # Cross-cutting dependencies (resource checkout, current user, RBAC)
│   └── v1/
│       ├── router.py        # Aggregates v1 feature routers
│       └── endpoints/       # HTTP route handlers (request parsing, status codes, response models)
├── schemas/                 # Public API request/response Pydantic models
├── services/                # Business logic, orchestration, transaction boundaries, service DI providers
└── repositories/            # Data access implementations, connection/client pools, internal row DTOs
```

*(Note: Environment and dependency management is handled via `uv` using `pyproject.toml` and `uv.lock`.)*

---

## 3. Layer Responsibilities & Contracts

### `app/main.py` (Application Entry & Lifecycle)
* Instantiates `FastAPI` with an async `lifespan` context manager.
* Initializes external connection pools/clients on startup (attaching them to `app.state`) and closes them gracefully on shutdown.
* Registers global middleware, exception-to-HTTP mappers, and versioned API routers.

### `app/core/` (Cross-Cutting Configuration & Domain Primitives)
* **`config.py`:** Defines a `BaseSettings` class validating environment variables at startup.
* **`exceptions.py`:** Defines storage-agnostic domain exceptions raised by services and repositories.
* **`security.py`:** Contains stateless cryptographic and token helpers.

### `app/api/` (Transport / HTTP Layer)
* **`deps.py`:** Provides reusable `Annotated[..., Depends(...)]` aliases for cross-cutting concerns such as checking out a per-request connection from `app.state`, resolving the authenticated user (`CurrentUser`), and enforcing permissions.
* **`v1/endpoints/`:** Thin route handlers responsible only for:
  1. Validating incoming HTTP payloads via `schemas/`.
  2. Calling one or more methods on an injected service.
  3. Returning serialized output matching `response_model` and explicit `fastapi.status` codes.

### `app/schemas/` (API Data Transfer Objects)
* Separates input contracts (`*Create`, `*Update`) from output contracts (`*Response`).
* Prevents internal attributes (password hashes, internal flags, raw join metadata) from leaking into API responses.

### `app/services/` (Business Logic Layer)
* Encapsulates domain rules, validations, multi-step workflows, and orchestration across multiple repositories or external services.
* Receives repository or client instances via `__init__` (stored as private attributes such as `self._repo`) rather than instantiating connections directly.
* Defines feature-scoped dependency providers (e.g., `get_<domain>_service` and `<Domain>ServiceDep`) so `app/api/deps.py` stays small and focused on cross-cutting dependencies.
* Coordinates atomic units of work / transaction boundaries when an operation spans multiple repository calls.

### `app/repositories/` (Persistence & External Adapter Layer)
* Encapsulates all interactions with external stateful systems (databases, caches, search engines, queues).
* Accepts a request-scoped connection/client in `__init__` and exposes domain-oriented methods (e.g., `get_by_id`, `create`, `list_with_category`).
* Maps raw external records into typed internal row DTOs (`dataclass` or internal `Pydantic` models) before returning them to `services/`.

---

## 4. End-to-End Request Lifecycle

1. **Startup (`lifespan`):** `app/main.py` opens connection pools/clients for configured external services and stores references on `app.state`.
2. **Request Arrival:** FastAPI routes the HTTP request to a handler in `app/api/v1/endpoints/`.
3. **Dependency Resolution:**
   * `app/api/deps.py` borrows a connection/client from `app.state` for the duration of the request.
   * The endpoint's service dependency instantiates the required repository (passing the connection) and injects it into the service.
4. **Execution:**
   * The endpoint validates input against `app/schemas/`.
   * The service executes business logic and calls repository methods.
   * The repository executes storage-specific operations and returns typed DTOs.
5. **Response & Teardown:** The endpoint returns the response DTO; `deps.py` releases the borrowed connection back to its pool.

---

## 5. Agent Guidelines for Adding or Modifying Features

When modifying this repository or adding a new domain feature, follow this sequence:

1. **Define Contracts First:** Add request/response models in `app/schemas/` and internal record DTOs in `app/repositories/` (or `app/models/` if shared).
2. **Implement Data Access (`app/repositories/`):** Create or extend a repository class receiving a connection/client via `__init__`. Keep all query syntax, serialization, and driver-specific exceptions contained here.
3. **Implement Business Logic (`app/services/`):** Create or extend a service class receiving the repository via `__init__`. Expose a `get_<name>_service` factory and `Annotated` dependency alias in the service module.
4. **Expose HTTP Endpoints (`app/api/v1/endpoints/`):** Create thin route handlers injecting the service alias and cross-cutting dependencies from `app/api/deps.py`, then register the router in `app/api/v1/router.py`.
5. **Write Isolated Tests:**
   * **Unit test services** by injecting fake/mock repositories into `Service(fake_repo)`.
   * **Unit test repositories** by injecting fake connections/clients to verify query parameters and DTO mapping.
   * **Test endpoints** using `app.dependency_overrides` to swap dependencies without requiring live external infrastructure.

---

## 6. Supported External Services

This template is built to expand across multiple stateful backends (relational databases, document stores, caches, and message brokers) by isolating driver lifecycles in `main.py` / `deps.py` and access patterns in `repositories/`.

| Service | Role | Status | Integration Guide |
| :--- | :--- | :--- | :--- |
| **PostgreSQL** | Primary relational database | Supported | [PostgreSQL Integration Guide](./postgresql_integration_guide.md) |
| **Redis** | Caching, rate limiting, ephemeral state | Planned | *Not yet implemented* |
| **MongoDB** | Document storage | Planned | *Not yet implemented* |
| **RabbitMQ** | Asynchronous messaging & event publishing | Planned | *Not yet implemented* |
