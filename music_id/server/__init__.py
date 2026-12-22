"""Local FastAPI + WebSocket backend for the modern Music-ID desktop application."""

from music_id.server.app import create_app
from music_id.server.manager import AppStateManager

__all__ = ["AppStateManager", "create_app"]
