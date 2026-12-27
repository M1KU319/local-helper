"""Host wiring for local capabilities and optional, already configured adapters."""
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import Field

from . import archive_tools, local_tools
from .contracts import Conflict, Contract
from .execution import Kernel


class Describe(Contract):
    name: str = Field(min_length=1, max_length=128)


class RequestArgs(Describe):
    args: dict
    operation_id: str
    timeout: float = Field(default=60, gt=0, le=1800)


class Operation(Contract):
    operation_id: str


def install(app, pool, settings, blobs, adapters):
    kernel = Kernel(pool, settings, [*local_tools.tools(blobs), *archive_tools.tools(blobs), *adapters], guard=local_tools.guard)

    def client(request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(401, "revoked")
        return kernel.client(token.strip())

    @app.get("/v1/tools")
    def available(request: Request):
        try:
            return client(request).list_tools()
        except Conflict as e:
            raise HTTPException(403, e.result.code) from None

    @app.post("/v1/tools/describe")
    def describe(request: Request, body: Describe):
        try:
            return client(request).describe_tool(body.name)
        except Conflict as e:
            raise HTTPException(403, e.result.code) from None

    @app.post("/v1/tools/call")
    def invoke(request: Request, body: RequestArgs):
        return client(request).call(**body.model_dump())

    @app.post("/v1/tools/{action}")
    def operation(request: Request, action: Literal["status", "result", "cancel"], body: Operation):
        caller = client(request)
        method = {"status": caller.status, "cancel": caller.cancel, "result": caller.result}[action]
        return method(body.operation_id)
