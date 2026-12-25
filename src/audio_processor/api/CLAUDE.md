# API Layer: Folder-Level Guidelines

> Scope: `src/audio_processor/api/` only. Root `CLAUDE.md` rules apply everywhere else.

## Route conventions

- Every route must declare `summary`, `description`, `response_model`, `status_code`, and `responses` in the decorator.
- Use `status.HTTP_*` constants from `fastapi`, never bare integers.
- All request bodies must be typed Pydantic models; no `dict` or `Any` parameters.

## Exception-to-HTTP mapping

Use the centralized exception hierarchy from `audio_processor.core.exceptions`:

| Exception | HTTP status |
|---|---|
| `ValidationError` | 422 Unprocessable Entity |
| `ResourceNotFoundError` | 404 Not Found |
| `AuthenticationError` | 401 Unauthorized |
| `AuthorizationError` | 403 Forbidden |
| `ExternalServiceError` | 502 Bad Gateway |
| `BusinessLogicError` | 409 Conflict |

`register_error_handlers` in `errors.py` maps these automatically. An exception that carries an agreed `ErrorCode`
takes that code's status from `ERROR_HTTP_STATUS` instead. Routes refuse a request with `CodedHTTPError`, which names
a `RequestErrorCode` or `ErrorCode`. Do not return raw dicts for errors; raise the appropriate exception.

## Async conventions

- Route handlers must be `async def`; do not block the event loop with synchronous I/O.
- Background tasks go via ARQ (`enqueue_task` in `jobs/queue.py`), not `BackgroundTasks`, for durability.

## Adding a new endpoint

1. Add the route to `routes.py` with full decorator metadata.
2. Add a Pydantic request/response model to `models.py`.
3. Register the router in `__init__.py` if adding a new router file.
4. Update `docs/api-reference.md`, which is written by hand.
