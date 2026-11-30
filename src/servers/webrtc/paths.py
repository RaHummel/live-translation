"""Helpers to locate the MediaMTX media server binary managed by the app."""

from pathlib import Path

from constants import MEDIAMTX_BINARY


def get_mediamtx_dir(app_config_dir: Path) -> Path:
    """Directory where the MediaMTX binary and its config live."""
    return app_config_dir / 'mediamtx'


def find_mediamtx_binary(directory: Path) -> Path | None:
    """Return the path to the MediaMTX binary inside *directory*, if present."""
    candidate = directory / MEDIAMTX_BINARY
    return candidate if candidate.is_file() else None
