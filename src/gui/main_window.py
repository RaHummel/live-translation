import logging
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from config.config_manager import ConfigManager
from config.model.config_models import UserConfig
from controllers.output_server_coordinator import OutputServerCoordinator
from controllers.translation_controller import TranslationController
from gui.about_dialog import AboutDialog
from gui.advanced_settings_dialog import AdvancedSettings, AdvancedSettingsDialog
from gui.audio_widget import AudioWidget
from gui.live_output_widget import LiveOutputWidget
from gui.theme import load_stylesheet, status_label_style, themed_icon
from gui.translator_widget import TranslatorWidget
from servers.mumble.server_controller import MumbleServerController
from servers.webrtc.paths import get_mediamtx_dir
from servers.webrtc.server_controller import WebRTCServerController

LOGGER = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    # Signals for thread-safe UI updates
    status_message_signal = Signal(str, int)
    status_label_signal = Signal(str)
    start_button_signal = Signal(bool)
    stop_button_signal = Signal(bool)

    def __init__(self, config_manager: ConfigManager):
        super().__init__()
        self.setWindowTitle('Live Translation')
        self.setMinimumSize(1200, 750)
        self._config_manager = config_manager
        self._apply_hidden_settings(config_manager.config)

        # Actions are created here and reused
        self._create_actions()
        self._create_menu_bar()
        self._create_tool_bar()
        self._create_central_widget()
        self._create_status_bar()

        # Initialize the controllers
        self._controller = TranslationController()
        app_dir = ConfigManager.get_app_config_dir()
        self._mumble_server_controller = MumbleServerController(app_dir / 'murmur', self)
        self._webrtc_server_controller = WebRTCServerController(get_mediamtx_dir(app_dir), self)
        self._output_servers = OutputServerCoordinator(
            config_manager, self._mumble_server_controller, self._webrtc_server_controller, self
        )

        self._connect_signals()

        # Connect the target transcribe dashboard to the translator tab widget
        self.translator_tab_widget.add_target_lang_signal(self.live_output_dashboard.update_target_transcript_outputs)
        self.translator_tab_widget.add_target_lang_signal(self._handle_target_language_changed)
        self.translator_tab_widget.add_provider_changed_signal(self._handle_provider_changed)
        self._sync_speaker_target_languages()

        # Apply initial theme
        self._current_theme = self._config_manager.config.theme
        self._apply_theme(self._current_theme)

    def _connect_signals(self):
        """Connects all signals to their respective slots."""
        # Connect UI signals
        self.status_message_signal.connect(self._statusBar.showMessage)
        self.status_label_signal.connect(self._update_status_label)
        self.start_button_signal.connect(self.start_action.setEnabled)
        self.stop_button_signal.connect(self.stop_action.setEnabled)
        # Advanced settings only apply on the next start; lock them while translation is running.
        self.start_button_signal.connect(self.advanced_settings_action.setEnabled)
        self.start_button_signal.connect(self.translator_tab_widget.advanced_settings_button.setEnabled)
        self.translator_tab_widget.advanced_settings_requested.connect(self.advanced_settings_action.trigger)
        self.audio_tab_widget.output_method.currentTextChanged.connect(self._output_servers.stop_servers)

        # Connect controller signals
        self._controller.status_message_signal.connect(self.status_message_signal.emit)
        self._controller.status_label_signal.connect(self.status_label_signal.emit)
        self._controller.start_button_enabled.connect(self.start_button_signal.emit)
        self._controller.stop_button_enabled.connect(self.stop_button_signal.emit)
        self._controller.update_source_field_signal.connect(
            self.live_output_dashboard.update_source_transcription_field
        )
        self._controller.update_target_field_signal.connect(
            self.live_output_dashboard.update_target_transcription_field
        )

        # Connect MumbleServerController signals
        self._mumble_server_controller.status_changed.connect(lambda msg: self._statusBar.showMessage(msg, 3000))
        self._mumble_server_controller.status_changed.connect(self.audio_tab_widget.mumble_widget.set_server_status)
        self._mumble_server_controller.server_started.connect(
            lambda: self.audio_tab_widget.mumble_widget.set_server_running(True)
        )
        self._mumble_server_controller.server_stopped.connect(
            lambda: self.audio_tab_widget.mumble_widget.set_server_running(False)
        )
        self._mumble_server_controller.server_error.connect(
            lambda msg: QMessageBox.critical(self, 'Mumble Server Error', msg)
        )

        # Connect mumble widget manual server control buttons
        self.audio_tab_widget.mumble_widget.start_server_requested.connect(self._output_servers.start_mumble_server)
        self.audio_tab_widget.mumble_widget.stop_server_requested.connect(self._mumble_server_controller.stop)

        # Problems while preparing the output server before the translation starts
        self._output_servers.error.connect(lambda title, msg: QMessageBox.critical(self, title, msg))
        self._output_servers.warning.connect(lambda title, msg: QMessageBox.warning(self, title, msg))

        # Connect WebRTCServerController signals
        webrtc_widget = self.audio_tab_widget.webrtc_widget
        self._webrtc_server_controller.status_changed.connect(lambda msg: self._statusBar.showMessage(msg, 3000))
        self._webrtc_server_controller.status_changed.connect(webrtc_widget.set_server_status)
        self._webrtc_server_controller.server_started.connect(
            lambda: webrtc_widget.set_server_running(True, self._webrtc_server_controller.web_url())
        )
        self._webrtc_server_controller.server_stopped.connect(lambda: webrtc_widget.set_server_running(False))
        self._webrtc_server_controller.server_error.connect(
            lambda msg: QMessageBox.critical(self, 'WebRTC Server Error', msg)
        )
        self._webrtc_server_controller.server_error.connect(lambda _msg: webrtc_widget.set_server_running(False))
        webrtc_widget.start_server_requested.connect(self._handle_manual_webrtc_start)
        webrtc_widget.stop_server_requested.connect(self._webrtc_server_controller.stop)

        LOGGER.debug('All signals connected.')

    def _create_actions(self):
        """Initializes all QActions for reuse."""
        self.load_action = QAction('&Load Configuration...', self)
        self.load_action.setShortcut('Ctrl+L')
        self.load_action.setStatusTip('Load configuration from a JSON file')
        self.load_action.triggered.connect(self._load_config)

        self.save_action = QAction('&Save Configuration...', self)
        self.save_action.setShortcut('Ctrl+S')
        self.save_action.setStatusTip('Save current configuration to a JSON file')
        self.save_action.triggered.connect(self._save_config)

        self.exit_action = QAction('&Exit', self)
        self.exit_action.setShortcut('Ctrl+Q')
        self.exit_action.setStatusTip('Exit the application')
        self.exit_action.triggered.connect(self.close)

        self.start_action = QAction('Start Translation', self)
        self.start_action.triggered.connect(self._handle_start_button)
        self.start_action.setStatusTip('Start the translation service')

        self.stop_action = QAction('Stop Translation', self)
        self.stop_action.triggered.connect(self._handle_stop_button)
        self.stop_action.setStatusTip('Stop the translation service')
        self.stop_action.setEnabled(False)

        self.toggle_theme_action = QAction('Toggle Theme (Dark/Light)', self)
        self.toggle_theme_action.setStatusTip('Switch between Dark and Light mode')
        self.toggle_theme_action.triggered.connect(self._toggle_theme)

        self.about_action = QAction('About', self)
        self.about_action.setStatusTip('Show About dialog')
        self.about_action.triggered.connect(self._show_about_dialog)

        self.open_log_folder_action = QAction('Open Log Folder', self)
        self.open_log_folder_action.setStatusTip('Open the folder that contains application log files')
        self.open_log_folder_action.triggered.connect(self._open_log_folder)

        self.open_config_folder_action = QAction('Open Config Folder', self)
        self.open_config_folder_action.setStatusTip('Open the folder that contains application configuration files')
        self.open_config_folder_action.triggered.connect(self._open_config_folder)

        self.advanced_settings_action = QAction('Advanced Settings...', self)
        self.advanced_settings_action.setStatusTip('Audio and segmentation settings most users never need to change')
        self.advanced_settings_action.triggered.connect(self._show_advanced_settings)

    def _create_menu_bar(self):
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu('&File')
        file_menu.addAction(self.load_action)
        file_menu.addAction(self.save_action)
        file_menu.addSeparator()
        file_menu.addAction(self.exit_action)

        options_menu = menu_bar.addMenu('&Options')
        options_menu.addAction(self.advanced_settings_action)
        options_menu.addSeparator()
        options_menu.addAction(self.open_log_folder_action)
        options_menu.addAction(self.open_config_folder_action)

        view_menu = menu_bar.addMenu('&View')
        view_menu.addAction(self.toggle_theme_action)

        help_menu = menu_bar.addMenu('&Help')
        help_menu.addAction(self.about_action)

    def _create_tool_bar(self):
        tool_bar = QToolBar('File Actions')
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tool_bar)
        tool_bar.setIconSize(QSize(32, 32))
        tool_bar.addAction(self.load_action)
        tool_bar.addAction(self.save_action)
        tool_bar.addSeparator()
        tool_bar.addAction(self.start_action)
        tool_bar.addAction(self.stop_action)
        tool_bar.addSeparator()
        self.status_label = QLabel('Status: Ready')
        self.status_label.setStyleSheet(status_label_style(''))
        tool_bar.addWidget(self.status_label)

    def _create_central_widget(self):
        config = self._config_manager.config
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        content_layout = QHBoxLayout()

        self.tabs_config = QTabWidget(tabPosition=QTabWidget.TabPosition.North)
        self.tabs_config.tabBar().setUsesScrollButtons(False)
        self.audio_tab_widget = AudioWidget(config.input_settings, config.output_settings)
        self.translator_tab_widget = TranslatorWidget(config.translator_settings)
        self.tabs_config.addTab(self.audio_tab_widget, 'Audio')
        self.tabs_config.addTab(self.translator_tab_widget, 'Translator')
        content_layout.addWidget(self.tabs_config, 1)

        separator_line_v = QFrame(frameShape=QFrame.Shape.VLine, frameShadow=QFrame.Shadow.Sunken)
        content_layout.addWidget(separator_line_v)

        self.live_output_dashboard = LiveOutputWidget(config.translator_settings)
        content_layout.addWidget(self.live_output_dashboard, 1)
        main_layout.addLayout(content_layout, 1)

    def _create_status_bar(self):
        self._statusBar = QStatusBar()
        self.setStatusBar(self._statusBar)
        self._statusBar.showMessage('Application Ready', 3000)

    def _show_about_dialog(self) -> None:
        try:
            dlg = AboutDialog(self)
            dlg.exec()
        except Exception as e:
            LOGGER.exception('Failed to open About dialog: %s', e)
            QMessageBox.warning(self, 'About', 'Could not open About dialog.')

    def _apply_hidden_settings(self, config: UserConfig) -> None:
        """Keeps settings that are not shown in the tabs, so they survive collecting the config."""
        self._advanced_settings = AdvancedSettings.from_config(config)

    def _show_advanced_settings(self) -> None:
        dialog = AdvancedSettingsDialog(self._advanced_settings, self)
        if dialog.exec() == AdvancedSettingsDialog.DialogCode.Accepted:
            self._advanced_settings = dialog.get_settings()
            self._statusBar.showMessage('Advanced settings applied. Save the configuration to keep them.', 5000)
            LOGGER.debug(f'Advanced settings updated: {self._advanced_settings}')

    def _open_log_folder(self) -> None:
        self._open_folder(ConfigManager.get_log_dir(), 'Open Log Folder')

    def _open_config_folder(self) -> None:
        self._open_folder(ConfigManager.get_app_config_dir(), 'Open Config Folder')

    def _open_folder(self, folder: Path, title: str) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            LOGGER.error(f'Could not open folder: {folder}')
            QMessageBox.warning(self, title, f'Could not open folder:\n{folder}')

    def _load_config(self):
        file_path, _ = QFileDialog.getOpenFileName(self, 'Select configuration file', '', 'JSON Files (*.json)')
        if not file_path:
            self._statusBar.showMessage('No configuration file selected.', 3000)
            return

        try:
            config = self._config_manager.load_config(file_path)
            self._populate_config_data(config)
            self._statusBar.showMessage(f'Configuration loaded from {file_path}', 3000)
            self._update_status_label('Status: Config Loaded')
            LOGGER.debug(f'Configuration loaded from "{file_path}".')
        except Exception as e:
            error_msg = f'Error loading configuration from "{file_path}": {e}'
            LOGGER.error(error_msg, exc_info=True)
            QMessageBox.critical(self, 'Configuration Load Error', error_msg)
            self._statusBar.showMessage('Configuration load failed.', 5000)
            self._update_status_label('Status: Config Error')

    def _save_config(self):
        reply = QMessageBox.question(
            self,
            'Save Configuration',
            'Are you sure you want to overwrite the configuration file with the current settings?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._statusBar.showMessage('Save operation cancelled.', 3000)
            LOGGER.debug('Configuration save cancelled by user.')
            return

        try:
            config_data = self._collect_config_data()
            self._config_manager.store_config(config_data)
            self._statusBar.showMessage('Configuration saved.', 3000)
            LOGGER.debug('Configuration saved successfully.')
        except Exception as e:
            error_msg = f'Error saving configuration: {e}'
            LOGGER.error(error_msg, exc_info=True)
            self._statusBar.showMessage(error_msg, 5000)
            QMessageBox.critical(self, 'Configuration Save Error', error_msg)

    def _populate_config_data(self, config: UserConfig):
        self._apply_hidden_settings(config)
        self.audio_tab_widget.update_settings(config.input_settings, config.output_settings)
        self.translator_tab_widget.update_settings(config.translator_settings)
        self.live_output_dashboard.update_settings(config.translator_settings)
        self._sync_speaker_target_languages()
        LOGGER.debug('GUI widgets populated with new configuration data.')

    def _collect_config_data(self) -> UserConfig:
        """Collects all configuration data from the GUI widgets."""
        LOGGER.debug('Collecting configuration data from GUI.')
        try:
            advanced = self._advanced_settings
            dashboard = self.live_output_dashboard
            input_settings = self.audio_tab_widget.get_input_settings(
                input_sample_rate=advanced.input_sample_rate, input_channels=advanced.input_channels
            )
            output_settings = self.audio_tab_widget.get_output_settings(
                output_sample_rate=advanced.output_sample_rate,
                chunk_len=advanced.chunk_len,
                mumble_superuser_password=self._config_manager.config.output_settings.mumble_settings.superuser_password,
            )
            translator_settings = self.translator_tab_widget.get_settings(
                segmentation=replace(advanced.segmentation),
                show_source_transcript=dashboard.show_source_transcript_checkbox.isChecked(),
                show_transcript=dashboard.is_target_transcript_shown,
            )
            return UserConfig(input_settings, output_settings, translator_settings, theme=self._current_theme)
        except Exception as e:
            LOGGER.error('Error while collecting config data from GUI widgets.', exc_info=True)
            raise ValueError('Invalid configuration data in GUI. Please check all fields.') from e

    def _handle_provider_changed(self, _provider: str) -> None:
        # Re-apply provider-specific transcript visibility from TranslatorSettings when switching tabs.
        self.live_output_dashboard.update_settings(self.translator_tab_widget.get_translator_settings())
        self._sync_speaker_target_languages()

    def _handle_target_language_changed(self, _language: str, _enabled: bool) -> None:
        self._sync_speaker_target_languages()

    def _sync_speaker_target_languages(self) -> None:
        if hasattr(self, 'audio_tab_widget') and hasattr(self, 'translator_tab_widget'):
            languages = self._get_active_target_languages()
            self.audio_tab_widget.speaker_widget.set_target_languages(languages)
            # Keep the WebRTC web UI channel list in sync, also while the server is already running.
            if hasattr(self, '_webrtc_server_controller'):
                self._webrtc_server_controller.set_channels(languages)

    def _get_active_target_languages(self) -> set[str]:
        """All currently checked target languages of the active translator provider."""
        return self.translator_tab_widget.active_provider_widget().active_target_languages()

    def _handle_start_button(self):
        """Prepares the output server (if needed) and starts the translation service."""
        try:
            self.live_output_dashboard.clear_transcripts()
            current_config = self._collect_config_data()
            self._output_servers.start_translation(
                current_config,
                self._get_active_target_languages(),
                lambda config, hub: self._controller.start_service(config, transcript_hub=hub),
            )
        except Exception as e:
            QMessageBox.warning(self, 'Validation Error', str(e))

    def _handle_manual_webrtc_start(self):
        """Handles manual server start from the WebRTC widget button."""
        self._output_servers.start_webrtc_server(
            self.audio_tab_widget.webrtc_widget.get_settings(), self._get_active_target_languages()
        )

    def _handle_stop_button(self):
        """Delegates service stop to the controller."""
        self._controller.stop_service()

    def closeEvent(self, event):
        """Handles graceful shutdown when the main window is closed."""
        LOGGER.info('Application closing. Initiating graceful shutdown.')
        self.stop_action.setEnabled(False)
        self._controller.stop_service()
        self._output_servers.stop_servers()
        event.accept()

    def _toggle_theme(self):
        """Switches between dark and light themes."""
        new_theme = 'light' if self._current_theme == 'dark' else 'dark'
        self._apply_theme(new_theme)

    def _apply_theme(self, theme_name: str):
        """Loads and applies the specified theme stylesheet."""
        style_content = load_stylesheet(theme_name)
        if style_content is None:
            self._statusBar.showMessage(f'Failed to load {theme_name} theme.', 3000)
            return

        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(style_content)
        else:
            LOGGER.warning('No QApplication instance available while applying theme stylesheet.')
        self._current_theme = theme_name
        self._update_icons()
        LOGGER.info(f'Switched to {theme_name} theme.')

    def _update_icons(self):
        """Updates icons based on the current theme."""
        icon_map = {
            self.load_action: 'open',
            self.save_action: 'save',
            self.start_action: 'start',
            self.stop_action: 'stop',
        }
        for action, icon_name in icon_map.items():
            icon = themed_icon(icon_name, self._current_theme)
            if icon is not None:
                action.setIcon(icon)

    def _update_status_label(self, text: str):
        """Updates the status label text and color based on the content."""
        self.status_label.setText(text)
        self.status_label.setStyleSheet(status_label_style(text))
