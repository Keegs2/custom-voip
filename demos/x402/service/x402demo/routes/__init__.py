"""HTTP routes of the service (contract C3)."""
from fastapi.responses import JSONResponse

from ..errors import Reply


def respond(reply: Reply) -> JSONResponse:
    return JSONResponse(reply.body, status_code=reply.status, headers=reply.headers)
