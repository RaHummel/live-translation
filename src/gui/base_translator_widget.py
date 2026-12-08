import contextlib
import logging
from abc import abstractmethod
from collections.abc import Callable
from functools import partial
from typing import Dict, Generic, List, TypeVar

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from config.model.config_models import AWSSettings, GoogleSettings, LanguageSettings
from constants import Provider
from constants.voices import TRANSLATOR
from utils.language_names import display_name, sorted_by_display_name

LOGGER = logging.getLogger(__name__)

SettingsT = TypeVar('SettingsT', AWSSettings, GoogleSettings)


class BaseTranslatorProviderWidget(QWidget, Generic[SettingsT]):
    """
    Base for provider-specific translator widgets (AWS, Google, ...).

    Builds the shared UI (connection group with region + credentials status, source language,
    engine selection and the target-language grid) and manages its state. Subclasses only provide
    the provider-specific data (regions, source languages, credentials handling) and assemble their
    settings object in `get_settings`.
    """

    target_lang_toggled = Signal(str, bool)

    #: Key of the provider in the TRANSLATOR voice table.
    provider: Provider
    #: Title of the connection group box.
    connection_title: str
    #: Tooltip of the region combo box.
    region_tooltip: str = 'Choose the cloud region.'

    def __init__(self, settings: SettingsT, parent: QWidget | None = None):
        super().__init__(parent)
        self._settings: SettingsT = settings
        self.target_lang_checkboxes: Dict[str, QCheckBox] = {}
        self.voice_selectors: Dict[str, QComboBox] = {}
        self.target_lang_containers: Dict[str, QWidget] = {}
        self.language_engines_state: Dict[str, str] = {}
        self.language_voices_state: Dict[str, str] = {}
        self._highlighted_container: QWidget | None = None
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.timeout.connect(self._clear_highlight)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        self._build_connection_ui(main_layout)
        self._build_language_ui(main_layout)
        self._apply_target_language_state(settings.target_languages)
        self._update_credentials_status()

    # ------------------------------------------------------------------
    # Provider-specific hooks
    # ------------------------------------------------------------------

    @abstractmethod
    def _region_options(self) -> Dict[str, str]:
        """Return the selectable regions as {region_code: description}."""

    @abstractmethod
    def _source_languages(self) -> List[str]:
        """Return the language codes selectable as source language."""

    @abstractmethod
    def _credentials_ok(self) -> bool:
        """Return True if usable credentials are configured."""

    @abstractmethod
    def _open_credentials_dialog(self) -> None:
        """Open the provider-specific credentials dialog."""

    @abstractmethod
    def get_settings(self, show_source_transcript: bool, show_transcript: Callable[[str], bool]) -> SettingsT:
        """Collect the provider settings from the widget.

        Args:
            show_source_transcript: Whether the source transcript is shown (owned by the live output widget).
            show_transcript: Returns whether the transcript of a target language is shown.
        """

    def _on_region_changed(self, _index: int) -> None:
        """Hook: called when the user selects another region."""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def update_settings(self, settings: SettingsT) -> None:
        """Re-populate the widget from *settings* (e.g. after loading a configuration file)."""
        self._settings = settings
        self._select_region(settings.region)
        self._set_source_language(settings.source_language)
        self._apply_target_language_state(settings.target_languages)
        self._update_credentials_status()

    def region(self) -> str:
        return self.region_select.currentData() or self._settings.region

    def source_language(self) -> str:
        return self.source_lang_select.currentData() or self._settings.source_language

    def engine_names(self) -> List[str]:
        return list(TRANSLATOR[self.provider].keys())

    def active_target_languages(self) -> set[str]:
        """Language codes of all currently checked target languages."""
        return {lang for lang, checkbox in self.target_lang_checkboxes.items() if checkbox.isChecked()}

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_connection_ui(self, parent_layout: QVBoxLayout) -> None:
        connection_group = QGroupBox(self.connection_title)
        connection_layout = QVBoxLayout(connection_group)

        region_form_layout = QFormLayout()
        region_form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignHCenter)
        region_form_layout.setFormAlignment(Qt.AlignmentFlag.AlignHCenter)
        region_form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.region_select = QComboBox()
        for region_code, description in self._region_options().items():
            self.region_select.addItem(f'{region_code} ({description})', region_code)
        self._select_region(self._settings.region)
        self.region_select.setStatusTip('Select the region where your cloud resources are located.')
        self.region_select.setToolTip(self.region_tooltip)
        self.region_select.currentIndexChanged.connect(self._on_region_changed)
        region_form_layout.addRow('Region:', self.region_select)
        connection_layout.addLayout(region_form_layout)

        self.credentials_status_label = QLabel('Status: Initializing...')
        self.credentials_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        connection_layout.addWidget(self.credentials_status_label)

        credential_buttons_layout = QHBoxLayout()
        credential_buttons_layout.addStretch()
        self.manage_credentials_button = QPushButton('Manage Credentials')
        self.manage_credentials_button.clicked.connect(self._on_manage_credentials)
        credential_buttons_layout.addWidget(self.manage_credentials_button)
        credential_buttons_layout.addStretch()
        connection_layout.addLayout(credential_buttons_layout)

        parent_layout.addWidget(connection_group)

    def _build_language_ui(self, parent_layout: QVBoxLayout) -> None:
        """Builds the shared Language Settings group (source + engine + target grid)."""
        language_settings_group = QGroupBox('Language Settings')
        language_settings_layout = QVBoxLayout(language_settings_group)

        source_lang_form_layout = QFormLayout(fieldGrowthPolicy=QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.source_lang_select = QComboBox()
        self.source_lang_select.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.source_lang_select.setStatusTip('Select the language spoken by the input audio.')
        self.source_lang_select.setToolTip('Select the language spoken by the input audio.')
        self._populate_source_languages(self._settings.source_language)
        self.source_lang_select.currentIndexChanged.connect(lambda _index: self._rebuild_target_grid())

        source_lang_layout = QHBoxLayout()
        source_lang_layout.addWidget(self.source_lang_select)
        source_lang_layout.addStretch()
        source_lang_form_layout.addRow('Source Language:', source_lang_layout)

        engine_layout = QHBoxLayout()
        self.engine_select = QComboBox()
        self.engine_select.addItems(self.engine_names())
        self.engine_select.setCurrentText(self.engine_names()[0])
        self.engine_select.setToolTip(
            'Selects the synthesis/recognition engine tier. Different engines offer different '
            'languages, voices and quality/latency trade-offs.'
        )
        self.engine_select.setStatusTip('Choose the engine tier used for translation/voices.')
        self.engine_select.currentTextChanged.connect(lambda _engine: self._rebuild_target_grid())
        self.engine_select.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        engine_layout.addWidget(QLabel('Engine:'))
        engine_layout.addWidget(self.engine_select)
        engine_layout.addStretch()
        source_lang_form_layout.addRow(engine_layout)

        language_settings_layout.addLayout(source_lang_form_layout)
        language_settings_layout.addWidget(QLabel('Translation Target Languages:'))

        self.target_lang_search = QLineEdit()
        self.target_lang_search.setPlaceholderText('Search language…')
        self.target_lang_search.setClearButtonEnabled(True)
        self.target_lang_search.setStatusTip('Scroll to a target language.')
        self.target_lang_search.setToolTip('Type a display name to automatically scroll to the matching language.')
        self.target_lang_search.textChanged.connect(self._on_search_text_changed)
        language_settings_layout.addWidget(self.target_lang_search)

        # Target grid in scroll area
        self.target_scroll_area = QScrollArea(widgetResizable=True)
        self.target_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.target_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.scroll_content_widget = QWidget()
        self.target_grid_layout = QGridLayout(self.scroll_content_widget)
        self.target_grid_layout.setContentsMargins(5, 5, 5, 5)
        self.target_grid_layout.setSpacing(10)
        self.target_grid_layout.setColumnStretch(0, 1)
        self.target_grid_layout.setColumnStretch(1, 1)

        self.target_scroll_area.setWidget(self.scroll_content_widget)
        language_settings_layout.addWidget(self.target_scroll_area)
        parent_layout.addWidget(language_settings_group)

        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

    # ------------------------------------------------------------------
    # Region / source language / credentials
    # ------------------------------------------------------------------

    def _select_region(self, region_code: str) -> None:
        index = self.region_select.findData(region_code)
        if index >= 0:
            self.region_select.setCurrentIndex(index)

    def _populate_source_languages(self, preferred: str | None = None) -> None:
        """(Re-)fill the source language combo, keeping *preferred* (or the current selection) if possible."""
        selected = preferred or self.source_lang_select.currentData()
        self.source_lang_select.blockSignals(True)
        self.source_lang_select.clear()
        for lang in sorted_by_display_name(self._source_languages()):
            self.source_lang_select.addItem(display_name(lang), lang)
        self._set_source_language(selected)
        self.source_lang_select.blockSignals(False)

    def _set_source_language(self, lang_code: str | None) -> None:
        index = self.source_lang_select.findData(lang_code)
        if index >= 0:
            self.source_lang_select.setCurrentIndex(index)

    def _on_manage_credentials(self) -> None:
        self._open_credentials_dialog()
        self._update_credentials_status()

    def _update_credentials_status(self) -> None:
        if self._credentials_ok():
            status = "<font color='green'>Credentials OK.</font>"
        else:
            status = "<font color='red'>Credentials NOT found.</font>"
        self.credentials_status_label.setText(f'Status: {status}')

    # ------------------------------------------------------------------
    # Target language grid
    # ------------------------------------------------------------------

    def _collect_target_languages(self, show_transcript: Callable[[str], bool]) -> Dict[str, LanguageSettings]:
        """Current target languages with their engine/voice selection as LanguageSettings."""
        for lang, checkbox in self.target_lang_checkboxes.items():
            if checkbox.isChecked() and checkbox.isEnabled():
                self.language_voices_state[lang] = self.voice_selectors[lang].currentText()

        return {
            lang: LanguageSettings(
                voice_id=self.language_voices_state.get(lang, ''),
                engine=engine,
                show_transcript=show_transcript(lang),
            )
            for lang, engine in self.language_engines_state.items()
        }

    def _apply_target_language_state(self, target_languages: Dict[str, LanguageSettings]) -> None:
        """(Re-)apply the target language state from settings and rebuild the grid."""
        self.language_engines_state = {lang: settings.engine for lang, settings in target_languages.items()}
        self.language_voices_state = {lang: settings.voice_id for lang, settings in target_languages.items()}
        self._rebuild_target_grid()

    def _rebuild_target_grid(self) -> None:
        self._build_target_grid(self.engine_select.currentText(), self.source_language())

    def _build_target_grid(self, selected_engine: str, selected_source: str) -> None:
        clear_layout(self.target_grid_layout)
        self.target_lang_checkboxes.clear()
        self.voice_selectors.clear()
        self.target_lang_containers.clear()

        engine_voices: Dict[str, Dict[str, List[str]]] | None = TRANSLATOR[self.provider].get(selected_engine)
        if engine_voices is None:
            return

        row = 0
        col = 0
        num_cols = 2

        for lang in sorted_by_display_name(engine_voices.keys()):
            lang_label = display_name(lang)
            lang_selection_layout = QVBoxLayout()
            lang_selection_layout.setContentsMargins(0, 0, 0, 0)

            checkbox = QCheckBox(lang_label)

            assigned_engine = self.language_engines_state.get(lang)
            is_checked = assigned_engine is not None
            checkbox.blockSignals(True)
            checkbox.setChecked(is_checked)
            checkbox.blockSignals(False)

            is_source = lang == selected_source
            different_engine = is_checked and assigned_engine != selected_engine
            checkbox.setEnabled(not is_source and not different_engine)

            if different_engine:
                checkbox.setText(f'{lang_label} (in {assigned_engine})')
                font = checkbox.font()
                font.setStrikeOut(True)
                checkbox.setFont(font)
                checkbox.setToolTip(f"Already selected in '{assigned_engine}' engine.")
            elif is_source:
                checkbox.setToolTip('Cannot select source language as target.')
            else:
                checkbox.setToolTip(f'Enable translation to {lang_label}.')

            checkbox.toggled.connect(partial(self._on_lang_toggled, lang, engine=selected_engine))

            voice_selector = QComboBox()
            voices = engine_voices[lang].get('voice_ids', [])
            voice_selector.addItems(voices)

            if is_checked and not different_engine:
                voice_selector.setEnabled(True)
                voice_id = self.language_voices_state.get(lang)
                if voice_id is not None and voice_id in voices:
                    voice_selector.setCurrentText(voice_id)
            else:
                voice_selector.setEnabled(False)

            voice_selector.currentTextChanged.connect(partial(self._on_voice_changed, lang))
            checkbox.toggled.connect(partial(self._update_voice_selector, voice_selector, lang, bool(voices)))

            lang_selection_layout.addWidget(checkbox)
            lang_selection_layout.addWidget(voice_selector)

            lang_container = QWidget()
            lang_container.setLayout(lang_selection_layout)
            self.target_grid_layout.addWidget(lang_container, row, col)

            col += 1
            if col >= num_cols:
                col = 0
                row += 1

            self.target_lang_checkboxes[lang] = checkbox
            self.voice_selectors[lang] = voice_selector
            self.target_lang_containers[lang] = lang_container

        if col > 0:
            self.target_grid_layout.addItem(
                QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum),
                row,
                col,
            )
        self.target_grid_layout.addItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding),
            row + 1,
            0,
            1,
            num_cols,
        )

    def _on_search_text_changed(self, text: str) -> None:
        """Scrolls the target-language grid to the first language whose display name matches *text*."""
        search_text = text.strip().lower()
        if not search_text:
            return

        for lang in self.target_lang_checkboxes:
            if search_text in display_name(lang).lower():
                container = self.target_lang_containers.get(lang)
                if container is not None:
                    self.target_scroll_area.ensureWidgetVisible(container)
                    self._highlight_container(container)
                break

    def _highlight_container(self, container: QWidget) -> None:
        """Briefly highlights *container* so the scrolled-to result is visually noticeable."""
        self._highlight_timer.stop()
        self._clear_highlight()

        container.setStyleSheet('background-color: rgba(0, 102, 204, 90); border-radius: 4px;')
        self._highlighted_container = container
        self._highlight_timer.start(1000)

    def _clear_highlight(self) -> None:
        if self._highlighted_container is not None:
            with contextlib.suppress(RuntimeError):
                self._highlighted_container.setStyleSheet('')
            self._highlighted_container = None

    def _update_voice_selector(self, voice_selector: QComboBox, lang: str, has_voices: bool, checked: bool) -> None:
        voice_selector.setEnabled(checked and lang != self.source_language() and has_voices)

    def _on_lang_toggled(self, lang: str, state: bool, engine: str) -> None:
        if state:
            self.language_engines_state[lang] = engine
            self.language_voices_state[lang] = self.voice_selectors[lang].currentText()
        else:
            self.language_engines_state.pop(lang, None)
            self.language_voices_state.pop(lang, None)

        self.target_lang_toggled.emit(lang, state)

    def _on_voice_changed(self, lang: str, text: str) -> None:
        if lang in self.language_engines_state:
            self.language_voices_state[lang] = text


def clear_layout(layout: QLayout) -> None:
    """Recursively remove all items from a layout."""
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue

        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
            continue

        child_layout = item.layout()
        if child_layout is not None:
            clear_layout(child_layout)
            child_layout.deleteLater()
