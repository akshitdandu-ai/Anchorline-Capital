"""Vercel entrypoint (zero-config FastAPI). Exposes the ASGI app; no rewrites needed."""
from app.api import create_app

app = create_app()
