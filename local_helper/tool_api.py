"""Host wiring for local capabilities and optional, already configured adapters."""
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from . import archive_tools, local_tools
from .contracts import Conflict
from .execution import Kernel
from .tool_protocol import Describe, Operation, RequestArgs, rejected


class _ToolRoute(APIRoute):
    """An invalid tool envelope is rejected before dispatch, including on a standalone FastAPI host."""

    def get_route_handler(self):
        invoke = super().get_route_handler()

        async def checked(request):
            try:
                return await invoke(request)
            except RequestValidationError as error:
                failure = rejected(error.body, error.errors())
                return JSONResponse(asdict(failure), status_code=422, headers={"X-Tool-Rejection": "envelope"})

        return checked


def install(app, pool, settings, blobs, adapters):
    router = APIRouter(route_class=_ToolRoute)
    kernel = Kernel(pool, settings, [*local_tools.tools(blobs), *archive_tools.tools(blobs), *adapters], guard=local_tools.guard)

    def client(request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(401, "revoked")
        return kernel.client(token.strip())

    @router.get("/v1/tools")
    def available(request: Request):
        try:
            return client(request).list_tools()
        except Conflict as e:
            raise HTTPException(403, e.result.code) from None

    @router.post("/v1/tools/describe")
    def describe(request: Request, body: Describe):
        try:
            return client(request).describe_tool(body.name)
        except Conflict as e:
            raise HTTPException(403, e.result.code) from None

    @router.post("/v1/tools/call")
    def invoke(request: Request, body: RequestArgs):
        return client(request).call(**body.model_dump())

    @router.post("/v1/tools/{action}")
    def operation(request: Request, action: Literal["status", "result", "cancel"], body: Operation):
        caller = client(request)
        method = {"status": caller.status, "cancel": caller.cancel, "result": caller.result}[action]
        return method(body.operation_id)

    app.include_router(router)
