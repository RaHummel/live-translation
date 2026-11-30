import logging
import os
from collections.abc import Callable
from typing import Dict, List, Optional

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from config.model.config_models import GoogleSettings
from constants import Provider
from constants.cloud import GOOGLE_STT_MODELS, GOOGLE_STT_REGIONS
from gui.base_translator_widget import BaseTranslatorProviderWidget

LOGGER = logging.getLogger(__name__)


class GoogleWidget(BaseTranslatorProviderWidget[GoogleSettings]):
    """Settings widget for Google Cloud (region, credentials file, source and target languages).

    The Speech-to-Text model is derived from the selected region (see `GOOGLE_STT_REGIONS`),
    so the selectable source languages change with the region.
    """

    provider = Provider.GOOGLE
    connection_title = 'Google Connection Settings'
    region_tooltip = (
        'Choose your Google Cloud region. The Speech-to-Text model is chosen automatically based on the region.'
    )

    def __init__(self, google_settings: GoogleSettings, parent: Optional[QWidget] = None):
        self._credentials_path: str = google_settings.credentials_path
        super().__init__(google_settings, parent)

    def update_settings(self, settings: GoogleSettings) -> None:
        self._credentials_path = settings.credentials_path
        super().update_settings(settings)

    def get_settings(self, show_source_transcript: bool, show_transcript: Callable[[str], bool]) -> GoogleSettings:
        return GoogleSettings(
            credentials_path=self._credentials_path,
            source_language=self.source_language(),
            show_source_transcript=show_source_transcript,
            target_languages=self._collect_target_languages(show_transcript),
            # Config-file only setting, not shown in the GUI.
            endpointing_sensitivity=self._settings.endpointing_sensitivity,
            region=self.region(),
        )

    def _region_options(self) -> Dict[str, str]:
        return GOOGLE_STT_REGIONS

    def _source_languages(self) -> List[str]:
        model = GOOGLE_STT_REGIONS.get(self.region(), 'chirp_3')
        return GOOGLE_STT_MODELS.get(model, [])

    def _on_region_changed(self, _index: int) -> None:
        """Offer only the source languages supported by the new region's model."""
        self._populate_source_languages()
        self._rebuild_target_grid()

    def _credentials_ok(self) -> bool:
        return bool(self._credentials_path) and os.path.exists(self._credentials_path)

    def _open_credentials_dialog(self) -> None:
        dialog = GoogleCredentialsDialog(self._credentials_path, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._credentials_path = dialog.get_credentials_path()
            LOGGER.info('Google credentials path updated.')


class GoogleCredentialsDialog(QDialog):
    """Dialog for selecting the Google Cloud Service Account JSON key file."""

    def __init__(self, current_path: str = '', parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle('Manage Google Cloud Credentials')
        self.setMinimumWidth(500)
        self._setup_ui(current_path)

    def get_credentials_path(self) -> str:
        return self.path_input.text()

    def _setup_ui(self, current_path: str) -> None:
        main_layout = QVBoxLayout(self)
        form_layout = QFormLayout()

        path_layout = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setMinimumWidth(380)
        self.path_input.setPlaceholderText('Path to Google Cloud Service Account JSON...')
        self.path_input.setText(current_path)
        self.path_input.setReadOnly(True)

        browse_button = QPushButton('Browse...')
        browse_button.clicked.connect(self._browse)

        path_layout.addWidget(self.path_input)
        path_layout.addWidget(browse_button)
        form_layout.addRow('Credentials JSON:', path_layout)
        main_layout.addLayout(form_layout)

        self.button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        main_layout.addWidget(self.button_box)

    def _browse(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, 'Select Google Cloud Service Account JSON', '', 'JSON Files (*.json)'
        )
        if file_path:
            self.path_input.setText(file_path)
