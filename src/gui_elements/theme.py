"""Theme (light/dark) helpers: stylesheet loading, theme-dependent icons and status colors."""

import logging
from pathlib import Path

from PySide6.QtGui import QIcon

LOGGER = logging.getLogger(__name__)

STYLES_DIR = Path(__file__).resolve().parent.parent / 'styles'
ICONS_DIR = STYLES_DIR / 'icons'

_STATUS_LABEL_BASE_STYLE = 'font-weight: bold; padding: 0 10px;'


def load_stylesheet(theme_name: str) -> str | None:
    """Returns the QSS of *theme_name* with ``%STYLE_DIR%`` resolved, or None if it can't be read."""
    style_file = STYLES_DIR / f'{theme_name}_theme.qss'
    try:
        content = style_file.read_text(encoding='utf-8')
    except OSError as e:
        LOGGER.error('Failed to open stylesheet %s: %s', style_file, e)
        return None
    # Absolute path to the styles directory (for icons); forward slashes for QSS compatibility.
    return content.replace('%STYLE_DIR%', STYLES_DIR.as_posix())


def themed_icon(name: str, theme_name: str) -> QIcon | None:
    """Returns the icon *name* (e.g. 'open') in the variant matching *theme_name*, or None if missing."""
    suffix = '_white' if theme_name == 'dark' else ''
    icon_path = ICONS_DIR / f'{name}{suffix}.png'
    if not icon_path.exists():
        LOGGER.warning('Icon not found: %s', icon_path)
        return None
    return QIcon(str(icon_path))


def status_label_style(text: str) -> str:
    """Stylesheet for the toolbar status label: green while running, red on errors."""
    lower_text = text.lower()
    if 'running' in lower_text:
        return f'{_STATUS_LABEL_BASE_STYLE} color: #2ecc71;'
    if 'error' in lower_text:
        return f'{_STATUS_LABEL_BASE_STYLE} color: #e74c3c;'
    return _STATUS_LABEL_BASE_STYLE
