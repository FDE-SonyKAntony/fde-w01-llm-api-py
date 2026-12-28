"""ASGI entry point: `uv run uvicorn app.main:app --reload --port 8000`.

API + console in one process: FastAPI routes first, then the NiceGUI console mounted on top
(see app/ui/). Tests import `app.factory.create_app` instead, so they never touch this module.
"""

from app.factory import create_app

app = create_app()
