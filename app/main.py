from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.data_store import DEFAULT_ACTIONS_LOG, DEFAULT_DATA_DIR, DataStore, ToolError
from app.tools import TOOL_DEFINITIONS, TOOL_HANDLERS


def _error_response(code: str, message: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "error": {"code": code, "message": message}},
    )


def create_app(
    data_dir: Path = DEFAULT_DATA_DIR,
    actions_log_path: Path = DEFAULT_ACTIONS_LOG,
) -> FastAPI:
    app = FastAPI(title="Alcovia Assistant Tool Layer", version="1.0.0")
    store = DataStore(data_dir=data_dir, actions_log_path=actions_log_path)
    app.state.store = store

    @app.get("/tools")
    def list_tools() -> Dict[str, Any]:
        return {"tools": TOOL_DEFINITIONS}

    @app.post("/reset")
    def reset_state() -> Dict[str, Any]:
        store.reset()
        return {"ok": True, "data": {"reset": True}}

    @app.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, request: Request) -> JSONResponse:
        handler = TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return _error_response("not_found", f"Unknown tool '{tool_name}'.", status_code=404)

        try:
            body: Any = await request.json()
        except Exception:
            return _error_response("invalid_request", "Request body must be valid JSON.")

        if not isinstance(body, dict):
            return _error_response("invalid_request", "Request body must be a JSON object.")

        allowed_envelope = {"caller_id", "role", "args"}
        extra_envelope = set(body.keys()) - allowed_envelope
        if extra_envelope:
            return _error_response(
                "invalid_request",
                f"Unexpected top-level field(s): {', '.join(sorted(extra_envelope))}.",
            )

        caller_id: Optional[Any] = body.get("caller_id")
        role: Optional[Any] = body.get("role")
        args: Any = body.get("args", {})

        try:
            data = handler(store, caller_id, role, args)
        except ToolError as exc:
            return _error_response(exc.code, exc.message, status_code=exc.http_status)

        return JSONResponse(status_code=200, content={"ok": True, "data": data})

    return app


app = create_app()
