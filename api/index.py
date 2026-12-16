"""Vercel serverless entrypoint (ASGI). All routes are rewritten here by vercel.json.
If configuration is invalid the app still starts and answers 503 with the (secret-free) reason, instead of crashing."""
from app.config import ConfigError

try:
    from app.api import create_app

    app = create_app()
except ConfigError as _ex:
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    _msg = str(_ex)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def misconfigured(path: str = ""):
        return JSONResponse({"ok": False, "error": "service is not configured", "detail": _msg, "trading": "disabled"}, status_code=503)
