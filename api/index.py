"""Vercel serverless entrypoint (ASGI). All routes are rewritten here by vercel.json."""
from app.api import create_app

app = create_app()
