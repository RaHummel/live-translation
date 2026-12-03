import io
import logging
from pathlib import Path

import segno
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

LOGGER = logging.getLogger(__name__)


def make_qr_png(data: str, scale: int = 10, border: int = 4) -> bytes:
    """Render *data* as QR code PNG bytes."""
    qr = segno.make(data, error='m')
    buffer = io.BytesIO()
    qr.save(buffer, kind='png', scale=scale, border=border, dark='black', light='white')
    return buffer.getvalue()


def save_qr(data: str, path: Path, scale: int = 10, border: int = 4) -> None:
    """Save *data* as QR code. The format (png/svg/pdf/…) is derived from the file extension."""
    segno.make(data, error='m').save(str(path), scale=scale, border=border, dark='black', light='white')


class QrCodeDialog(QDialog):
    """Shows a QR code for the web UI URL and allows saving it as PNG or SVG."""

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self._url = url
        self.setWindowTitle('Web UI QR Code')

        layout = QVBoxLayout(self)

        title = QLabel('Scan to open the live translation in your browser')
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet('font-weight: bold;')
        layout.addWidget(title)

        self._qr_label = QLabel()
        self._qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Always white background, so the code stays scannable in dark mode.
        self._qr_label.setStyleSheet('background: white; padding: 8px;')
        pixmap = QPixmap()
        pixmap.loadFromData(make_qr_png(url), 'PNG')
        self._qr_label.setPixmap(pixmap)
        layout.addWidget(self._qr_label)

        url_label = QLabel(f'<a href="{url}">{url}</a>')
        url_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        url_label.setOpenExternalLinks(True)
        layout.addWidget(url_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        save_btn = QPushButton('Save QR Code…')
        save_btn.setToolTip('Save the QR code as PNG or SVG, e.g. to print it.')
        buttons.addButton(save_btn, QDialogButtonBox.ButtonRole.ActionRole)
        save_btn.clicked.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_save(self):
        file_path, selected_filter = QFileDialog.getSaveFileName(
            self, 'Save QR Code', 'live-translation-qr.png', 'PNG Image (*.png);;SVG Image (*.svg)'
        )
        if not file_path:
            return
        path = Path(file_path)
        if path.suffix.lower() not in ('.png', '.svg'):
            path = path.with_suffix('.svg' if 'svg' in selected_filter.lower() else '.png')
        try:
            save_qr(self._url, path)
            LOGGER.info('QR code saved to %s', path)
        except Exception as e:
            LOGGER.error('Could not save QR code: %s', e, exc_info=True)
            QMessageBox.critical(self, 'Save Failed', f'Could not save QR code:\n\n{e}')
