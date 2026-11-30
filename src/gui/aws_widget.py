import configparser
import logging
import os
from collections.abc import Callable
from typing import Dict, List, Optional, Tuple

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from config.model.config_models import AWSSettings
from constants import Provider
from constants.cloud import AWS_REGIONS
from constants.voices import TRANSLATOR
from gui.base_translator_widget import BaseTranslatorProviderWidget

LOGGER = logging.getLogger(__name__)


def get_aws_cred_path() -> Tuple[str, str]:
    """Returns (aws config dir, credentials file path)."""
    aws_dir = os.path.expanduser('~/.aws')
    return aws_dir, os.path.join(aws_dir, 'credentials')


class AWSWidget(BaseTranslatorProviderWidget[AWSSettings]):
    """Settings widget for Amazon Web Services (region, credentials, source and target languages)."""

    provider = Provider.AWS
    connection_title = 'AWS Connection Settings'
    region_tooltip = 'Choose your AWS region.'

    def get_settings(self, show_source_transcript: bool, show_transcript: Callable[[str], bool]) -> AWSSettings:
        return AWSSettings(
            region=self.region(),
            source_language=self.source_language(),
            show_source_transcript=show_source_transcript,
            target_languages=self._collect_target_languages(show_transcript),
        )

    def _region_options(self) -> Dict[str, str]:
        return AWS_REGIONS

    def _source_languages(self) -> List[str]:
        # AWS Transcribe languages = all languages that have a Polly voice in any engine.
        return list({lang for voices in TRANSLATOR[self.provider].values() for lang in voices})

    def _credentials_ok(self) -> bool:
        _, credentials_path = get_aws_cred_path()
        if not os.path.exists(credentials_path):
            return False
        try:
            parser = configparser.ConfigParser()
            parser.read(credentials_path)
            return (
                'default' in parser
                and 'aws_access_key_id' in parser['default']
                and 'aws_secret_access_key' in parser['default']
            )
        except Exception as e:
            LOGGER.error(f'Error reading AWS credentials file ({credentials_path}): {e}')
            return False

    def _open_credentials_dialog(self) -> None:
        if AWSCredentialsDialog(self).exec() == QDialog.DialogCode.Accepted:
            LOGGER.info('AWS credentials updated or saved.')


class AWSCredentialsDialog(QDialog):
    """Dialog for entering and saving AWS credentials."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle('Manage AWS Credentials')
        self.setMinimumWidth(400)
        self._aws_path, self._credentials_path = get_aws_cred_path()
        self._setup_ui()
        self._load_existing_credentials()

    def accept(self) -> None:
        access_key_id = self.access_key_id_input.text().strip()
        secret_access_key = self.secret_access_key_input.text().strip()

        if not access_key_id and not secret_access_key:
            reply = QMessageBox.question(
                self,
                'Confirm Clear',
                'All fields are empty. Do you want to clear your AWS credentials and region files?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.No:
                return

        if (access_key_id or secret_access_key) and (not access_key_id or not secret_access_key):
            QMessageBox.warning(
                self,
                'Input Error',
                'Both Access Key ID and Secret Access Key must be provided to save credentials.',
            )
            return

        try:
            os.makedirs(self._aws_path, exist_ok=True)

            credentials_config = configparser.ConfigParser()
            if os.path.exists(self._credentials_path):
                credentials_config.read(self._credentials_path)

            if not access_key_id and not secret_access_key:
                if 'default' in credentials_config:
                    del credentials_config['default']
            else:
                credentials_config['default'] = {
                    'aws_access_key_id': access_key_id,
                    'aws_secret_access_key': secret_access_key,
                }

            with open(self._credentials_path, 'w') as cred_file:
                credentials_config.write(cred_file)

            LOGGER.debug('AWS credentials and config saved successfully.')
            super().accept()
        except Exception as e:
            LOGGER.error(f'Failed to save AWS credentials/config: {e}')
            QMessageBox.critical(self, 'Save Error', f'Failed to save AWS credentials/config: {e}')

    def _setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        form_layout = QFormLayout()

        self.access_key_id_input = QLineEdit()
        self.access_key_id_input.setMinimumWidth(330)
        self.access_key_id_input.setPlaceholderText('Enter AWS Access Key ID (e.g., AKIAIOSFODNN7EXAMPLE)')
        form_layout.addRow('Access Key ID:', self.access_key_id_input)

        secret_layout = QHBoxLayout()
        self.secret_access_key_input = QLineEdit()
        self.secret_access_key_input.setMinimumWidth(330)
        self.secret_access_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret_access_key_input.setPlaceholderText(
            'Enter AWS Secret Access Key (e.g. wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY)'
        )

        self.toggle_secret_btn = QToolButton()
        self.toggle_secret_btn.setCheckable(True)
        self.toggle_secret_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogHelpButton))
        self.toggle_secret_btn.setToolTip('Show/Hide password')
        self.toggle_secret_btn.toggled.connect(self._toggle_secret_visibility)

        secret_layout.addWidget(self.secret_access_key_input)
        secret_layout.addWidget(self.toggle_secret_btn)
        form_layout.addRow('Secret Access Key:', secret_layout)

        main_layout.addLayout(form_layout)

        self.button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        main_layout.addWidget(self.button_box)

    def _toggle_secret_visibility(self, checked: bool) -> None:
        echo_mode = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        self.secret_access_key_input.setEchoMode(echo_mode)

    def _load_existing_credentials(self) -> None:
        if not os.path.exists(self._credentials_path):
            return
        try:
            parser = configparser.ConfigParser()
            parser.read(self._credentials_path)
            if 'default' in parser:
                self.access_key_id_input.setText(parser['default'].get('aws_access_key_id', ''))
                self.secret_access_key_input.setText(parser['default'].get('aws_secret_access_key', ''))
        except Exception as e:
            LOGGER.warning(f'Could not read AWS credentials file "{self._credentials_path}": {e}')
            QMessageBox.warning(self, 'Load Error', f'Could not read credentials file: {e}')
