"""The public API: a FastAPI application of its own, mounted at ``/v2``
(contract K6).

It is separate from the portal's application so that its OpenAPI document
(``/v2/openapi.json``, public) contains the public routes and nothing else,
and so that its authentication, error envelope, request ids, rate limit and
idempotency (``pv.gateway``) apply to every route in it, whoever adds one.
"""
from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.responses import ORJSONResponse

from pv import auth, errors, hello, routes_a, routes_b
from pv.flows import documents as flow_documents, routes as flow_routes, store as flow_store
from pv.gateway import Gateway

MOUNT_PATH = "/v2"

DESCRIPTION = """\
Place and control phone calls, manage numbers, and read what happened.

**Authentication.** `Authorization: Bearer <API key>`, or HTTP Basic with the
account SID as the user name and the API key as the password. Keys are made in
the portal (Programmable Voice, Developers).

**Conventions.** JSON; times are ISO 8601 UTC ending in `Z`; every response
carries `X-Request-Id`; errors are `{"error": {"code", "message",
"request_id", "doc_url"}}` with a stable `code`; lists are `{"data": [...],
"next_cursor": ...}` with `?limit=` (1 to 200, default 50) and `?cursor=`;
`Idempotency-Key` is honoured on every POST for 24 hours; the default rate
limit is 600 requests a minute per key (`429` with `Retry-After`).

**Emergency calls are not supported.** 911 and other emergency and service
numbers are refused.
"""


def create_app() -> FastAPI:
    app = FastAPI(
        title="Granite CRAG Programmable Voice API",
        version="2.0.0",
        description=DESCRIPTION,
        default_response_class=ORJSONResponse,
        openapi_url="/openapi.json",
        docs_url=None,
        redoc_url=None,
        root_path_in_servers=False,
        dependencies=[Depends(auth.gate)],
    )
    errors.install(app)
    app.add_middleware(Gateway)
    app.include_router(routes_a.router)
    for router in routes_b.routers:
        app.include_router(router, responses=routes_a.ERROR_RESPONSES)
    app.include_router(hello.router)
    # Programmable Voice flows: portal-only routes and the engine's documents;
    # neither is part of the public reference.
    app.include_router(flow_routes.router)
    app.include_router(flow_documents.router)
    app.add_exception_handler(flow_store.FlowInvalid, flow_routes.flow_invalid_response)

    def openapi() -> dict:
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version,
                                 description=app.description, routes=app.routes)
            # The document is read by people calling the mounted API: its
            # paths are the paths they call.
            schema["paths"] = {MOUNT_PATH + path: item for path, item in schema["paths"].items()}
            schema.setdefault("components", {})["securitySchemes"] = {
                "apiKey": {"type": "http", "scheme": "bearer",
                           "description": "An API key: `crag_live_...`."},
                "accountSidAndKey": {"type": "http", "scheme": "basic",
                                     "description": "User: the account SID. Password: an API key."},
            }
            schema["security"] = [{"apiKey": []}, {"accountSidAndKey": []}]
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
    return app


app = create_app()
