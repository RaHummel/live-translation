import logging
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config.model.config_models import SegmentationSettings, TranslatorSettings
from constants import Provider
from gui.aws_widget import AWSWidget
from gui.base_translator_widget import BaseTranslatorProviderWidget
from gui.google_widget import GoogleWidget

LOGGER = logging.getLogger(__name__)


class TranslatorWidget(QWidget):
    """Provider selection plus a stacked widget with the provider-specific settings (AWS, Google)."""

    provider_changed = Signal(str)
    advanced_settings_requested = Signal()

    def __init__(self, translator_settings: TranslatorSettings, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._translator_settings = translator_settings
        self._setup_ui()

    def update_settings(self, translator_settings: TranslatorSettings) -> None:
        """
        Updates the translation settings in the widget.

        Args:
            translator_settings (dict): User specific translation settings,
                                        typically loaded from a config file.
        """
        self._translator_settings = translator_settings
        self.translator_select.setCurrentText(translator_settings.translator)
        self.aws_tab_widget.update_settings(translator_settings.aws_settings)
        self.google_tab_widget.update_settings(translator_settings.google_settings)
        self._update_translation_fields(translator_settings.translator)

    def _setup_ui(self) -> None:
        """
        Sets up the user interface for the TranslatorConfigWidget.
        This includes the service selection and a stacked widget for provider-specific settings.
        """
        main_layout = QVBoxLayout(self)

        service_select_group = QGroupBox('Translation Service Selection')
        service_layout = QFormLayout(
            service_select_group,
            labelAlignment=Qt.AlignmentFlag.AlignHCenter,
            formAlignment=Qt.AlignmentFlag.AlignHCenter,
            fieldGrowthPolicy=QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow,
        )

        self.translator_select = QComboBox()
        self.translator_select.addItems([provider.value for provider in Provider])
        self.translator_select.setCurrentText(self._translator_settings.translator)
        self.translator_select.setStatusTip('Select the translation provider.')
        self.translator_select.setToolTip('Choose the translation provider to be used.')
        self.translator_select.currentTextChanged.connect(self._update_translation_fields)

        self.advanced_settings_button = QPushButton('Advanced…')
        self.advanced_settings_button.setToolTip('Audio and segmentation settings most users never need to change.')
        self.advanced_settings_button.setStatusTip('Open the advanced settings.')
        self.advanced_settings_button.clicked.connect(self.advanced_settings_requested.emit)

        provider_layout = QHBoxLayout()
        provider_layout.addWidget(self.translator_select, 1)
        provider_layout.addWidget(self.advanced_settings_button)

        service_layout.addRow('Service Provider:', provider_layout)
        main_layout.addWidget(service_select_group)

        self.translator_stacked = QStackedWidget()

        self.aws_tab_widget = AWSWidget(self._translator_settings.aws_settings)
        self.translator_stacked.addWidget(self.aws_tab_widget)

        self.google_tab_widget = GoogleWidget(self._translator_settings.google_settings)
        self.translator_stacked.addWidget(self.google_tab_widget)

        self._provider_widget_map: dict[str, BaseTranslatorProviderWidget] = {
            Provider.AWS: self.aws_tab_widget,
            Provider.GOOGLE: self.google_tab_widget,
        }

        self._update_translation_fields(self._translator_settings.translator)

        main_layout.addWidget(self.translator_stacked, 1)  # Allows the stacked widget to expand vertically
        self.setLayout(main_layout)

    def add_target_lang_signal(self, target_lang_connector: Callable) -> None:
        """Connects the `target_lang_toggled` signal of all provider widgets to *target_lang_connector*."""
        for widget in self._provider_widget_map.values():
            widget.target_lang_toggled.connect(target_lang_connector)

    def add_provider_changed_signal(self, provider_connector: Callable) -> None:
        self.provider_changed.connect(provider_connector)

    def get_translator_settings(self) -> TranslatorSettings:
        return self._translator_settings

    def get_settings(
        self,
        segmentation: SegmentationSettings,
        show_source_transcript: bool,
        show_transcript: Callable[[str], bool],
    ) -> TranslatorSettings:
        """Collects the translator settings of all providers from the GUI."""
        return TranslatorSettings(
            translator=self.translator_select.currentText(),
            aws_settings=self.aws_tab_widget.get_settings(show_source_transcript, show_transcript),
            google_settings=self.google_tab_widget.get_settings(show_source_transcript, show_transcript),
            segmentation=segmentation,
        )

    def active_provider_widget(self) -> BaseTranslatorProviderWidget:
        """Returns the settings widget of the currently selected translation provider."""
        return self._provider_widget_map.get(self.translator_select.currentText(), self.google_tab_widget)

    def _update_translation_fields(self, text: str) -> None:
        """
        Updates the displayed translation configuration fields based on the selected service provider.

        Args:
            text (str): The name of the selected translation service provider (e.g., "aws").
        """
        self._translator_settings.translator = text
        widget = self._provider_widget_map.get(text)
        if widget:
            self.translator_stacked.setCurrentWidget(widget)

        self.provider_changed.emit(text)
