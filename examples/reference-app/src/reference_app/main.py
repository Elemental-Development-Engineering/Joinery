"""ASGI entry point for container runtime."""

from __future__ import annotations

from reference_app.app import create_app

app = create_app()
