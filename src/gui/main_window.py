import logging
import sys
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
from constants import OutputMethod
from controllers.output_server_coordinator import OutputServerCoordinator
from controllers.translation_controller import ServiceStartupWorker, TranslationController
from core.factory import validate_audio_config
from gui.about_dialog import AboutDialog
from gui.advanced_settings_dialog import AdvancedSettings, AdvancedSettingsDialog
from gui.audio_widget import AudioWidget
from gui.live_output_widget import LiveOutputWidget
from gui.theme import load_stylesheet, status_label_style, themed_icon
from gui.translator_widget import TranslatorWidget
from servers.mumble.server_controller import MumbleServerController
from servers.uninstaller import ServerKind, ServerUninstaller, uninstall_pending_path
from servers.webrtc.paths import get_mediamtx_dir
from servers.webrtc.server_controller import WebRTCServerController
from utils.qt_worker import run_in_thread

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
        self._advanced_settings = AdvancedSettings.from_config(config_manager.config)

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
        self._preparing_service = False
        self._starting_service = False
        self._stop_servers_after_service = False
        self._closing = False
        self._uninstall_server: ServerKind | None = None

        self._connect_signals()
        self._refresh_server_management()

        # Connect the target transcribe dashboard to the translator tab widget
        self.translator_tab_widget.add_target_lang_signal(self.live_output_dashboard.update_target_transcript_outputs)
        self.translator_tab_widget.add_target_lang_signal(self._handle_target_language_changed)
        self.translator_tab_widget.add_provider_changed_signal(self._handle_provider_changed)
        self._sync_speaker_target_languages()
        self._update_audio_mode()

        # Apply initial theme
        self._current_theme = self._config_manager.config.theme
        self._apply_theme(self._current_theme)
        self._start_output_server_on_startup()

    def _start_output_server_on_startup(self) -> None:
        output = self._config_manager.config.output_settings
        if (
            output.output_method == OutputMethod.MUMBLE
            and not output.mumble_settings.use_custom_server
            and self._mumble_server_controller.is_installed()
        ):
            self._output_servers.start_mumble_server()
        elif output.output_method == OutputMethod.WEBRTC and self._webrtc_server_controller.is_installed():
            self._output_servers.start_webrtc_server(
                output.webrtc_settings,
                self._get_active_target_languages(),
                self._original_source_language(),
            )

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
        self.audio_tab_widget.output_method.currentTextChanged.connect(self._handle_output_method_changed)
        self.audio_tab_widget.mumble_widget.custom_server_changed.connect(self._handle_source_audio_changed)
        self.start_button_signal.connect(self._set_audio_settings_enabled)
        self._controller.service_stopped.connect(self._handle_service_stopped)
        self._controller.service_error.connect(self._handle_service_error)
        self._mumble_server_controller.shutdown_finished.connect(self._close_when_ready)
        self._webrtc_server_controller.shutdown_finished.connect(self._close_when_ready)
        for controller in (self._mumble_server_controller, self._webrtc_server_controller):
            controller.lifecycle_changed.connect(self._refresh_server_management)
            controller.status_changed.connect(self._refresh_server_management)
            controller.shutdown_finished.connect(self._refresh_server_management)
        self.audio_tab_widget.mumble_widget.uninstall_requested.connect(lambda: self._handle_uninstall_server('mumble'))
        self.audio_tab_widget.webrtc_widget.uninstall_requested.connect(lambda: self._handle_uninstall_server('webrtc'))
        for widget in (self.audio_tab_widget.mumble_widget, self.audio_tab_widget.webrtc_widget):
            widget.installation_changed.connect(self._refresh_server_management)
            widget.installation_changed.connect(self._close_when_ready)
        for widget in (
            self.translator_tab_widget.aws_tab_widget,
            self.translator_tab_widget.google_tab_widget,
        ):
            widget.source_lang_select.currentIndexChanged.connect(self._sync_speaker_target_languages)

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
        self.audio_tab_widget.mumble_widget.start_server_requested.connect(self._handle_manual_mumble_start)
        self.audio_tab_widget.mumble_widget.stop_server_requested.connect(self._mumble_server_controller.stop)

        # Problems while preparing the output server before the translation starts
        self._output_servers.error.connect(self._handle_output_server_error)
        self._output_servers.warning.connect(self._handle_output_server_warning)
        self._mumble_server_controller.server_error.connect(self._reset_preparation)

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
        self._webrtc_server_controller.server_error.connect(self._reset_preparation)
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
        self._apply_device_api_visibility()

    def _apply_device_api_visibility(self) -> None:
        """Manual sample rates expose every audio API entry so a specific API can be chosen."""
        self.audio_tab_widget.set_show_all_input_apis(self._advanced_settings.input_sample_rate is not None)
        self.audio_tab_widget.speaker_widget.set_show_all_apis(self._advanced_settings.output_sample_rate is not None)

    def _show_advanced_settings(self) -> None:
        dialog = AdvancedSettingsDialog(self._advanced_settings, self)
        if dialog.exec() == AdvancedSettingsDialog.DialogCode.Accepted:
            self._advanced_settings = dialog.get_settings()
            self._apply_device_api_visibility()
            self._sync_speaker_target_languages()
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
            input_settings = self.audio_tab_widget.get_input_settings(input_sample_rate=advanced.input_sample_rate)
            output_settings = self.audio_tab_widget.get_output_settings(
                output_sample_rate=advanced.output_sample_rate,
                chunk_len=advanced.chunk_len,
                mumble_superuser_password=self._config_manager.config.output_settings.mumble_settings.superuser_password,
                include_source_audio=advanced.include_source_audio,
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
            if hasattr(self, '_webrtc_server_controller') and not self._controller.is_active():
                self._webrtc_server_controller.set_channels(languages, self._original_source_language())
            if hasattr(self, '_controller'):
                self._update_audio_mode()

    def _original_source_language(self) -> str | None:
        audio = self.audio_tab_widget
        if self._advanced_settings.include_source_audio and audio.source_audio_available():
            return self.translator_tab_widget.active_provider_widget().source_language()
        return None

    def _update_audio_mode(self) -> None:
        original_only = self._original_source_language() is not None and not self._get_active_target_languages()
        self.start_action.setText('Start Original Audio' if original_only else 'Start Translation')
        self.start_action.setStatusTip(
            'Stream only the microphone without a cloud service.' if original_only else 'Start the translation service'
        )

    def _handle_source_audio_changed(self, *_args) -> None:
        self._sync_speaker_target_languages()

    def _set_audio_settings_enabled(self, enabled: bool) -> None:
        enabled = enabled and not self._maintenance_active()
        self.audio_tab_widget.set_source_settings_locked(not enabled)
        self.translator_tab_widget.translator_select.setEnabled(enabled)
        self.translator_tab_widget.translator_stacked.setEnabled(enabled)
        self.load_action.setEnabled(enabled)
        self.audio_tab_widget.output_method.setEnabled(not self._preparing_service and not self._maintenance_active())

    def _maintenance_active(self) -> bool:
        return (
            self._uninstall_server is not None
            or self.audio_tab_widget.mumble_widget.installing
            or self.audio_tab_widget.webrtc_widget.installing
        )

    def _refresh_server_management(self, *_args) -> None:
        idle = not self._preparing_service and not self._controller.is_active() and not self._closing
        available = idle and not self._maintenance_active()
        self.audio_tab_widget.mumble_widget.set_uninstall_allowed(
            available and not self._mumble_server_controller.has_active_resources()
        )
        self.audio_tab_widget.webrtc_widget.set_uninstall_allowed(
            available and not self._webrtc_server_controller.has_active_resources()
        )
        self._set_audio_settings_enabled(idle)
        self.start_action.setEnabled(available)
        self.save_action.setEnabled(not self._maintenance_active() and not self._closing)
        self.advanced_settings_action.setEnabled(available)
        self.translator_tab_widget.advanced_settings_button.setEnabled(available)

    def _handle_uninstall_server(self, server: ServerKind) -> None:
        controller = self._mumble_server_controller if server == 'mumble' else self._webrtc_server_controller

        def busy() -> bool:
            return (
                self._maintenance_active()
                or self._preparing_service
                or self._controller.is_active()
                or controller.has_active_resources()
                or self._closing
            )

        if busy():
            QMessageBox.warning(self, 'Server Busy', 'Stop the server and translation before uninstalling.')
            return
        name = 'Mumble' if server == 'mumble' else 'WebRTC'
        message = (
            f'Uninstall the {name} server?\n\n'
            'All its local server files, configurations, logs and settings will be removed.'
        )
        if server == 'mumble':
            message += '\nThis also deletes the channel database, certificates and SuperUser password.'
            if sys.platform == 'win32':
                message += (
                    '\nThe systemwide Mumble Server will be uninstalled (administrator privileges may be required).'
                )
        message += '\n\nWindows Firewall rules and all other LiveTranslation settings will be kept.'
        if (
            QMessageBox.question(
                self,
                f'Uninstall {name} Server',
                message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        # A modal dialog processes events; recheck after it closes.
        if busy():
            QMessageBox.warning(self, 'Server Busy', 'Stop the server and translation before uninstalling.')
            return
        self._uninstall_server = server
        self._output_servers.cancel_start()
        self._refresh_server_management()
        widget = self.audio_tab_widget.mumble_widget if server == 'mumble' else self.audio_tab_widget.webrtc_widget
        widget._install_btn.setText('Uninstalling...')
        self._uninstaller = ServerUninstaller(server, ConfigManager.get_app_config_dir())
        self._uninstall_thread = run_in_thread(
            self, self._uninstaller, self._uninstaller.run, self._uninstaller.finished, self._on_uninstall_finished
        )
        self._uninstall_thread.finished.connect(self._on_uninstall_thread_finished)

    def _on_uninstall_finished(self, success: bool, error: str) -> None:
        server = self._uninstall_server
        if server is None:
            return
        widget = self.audio_tab_widget.mumble_widget if server == 'mumble' else self.audio_tab_widget.webrtc_widget
        if success:
            controller = self._mumble_server_controller if server == 'mumble' else self._webrtc_server_controller
            controller.reset_server_settings()
            try:
                self._config_manager.reset_server_settings(server)
                uninstall_pending_path(server, ConfigManager.get_app_config_dir()).unlink(missing_ok=True)
            except (OSError, ValueError) as failure:
                LOGGER.error('Could not persist reset %s settings: %s', server, failure, exc_info=True)
                success = False
                error = (
                    f'Server files were removed, but settings cleanup is incomplete:\n{failure}\n'
                    'Retry Uninstall to finish cleanup.'
                )
            settings = self._config_manager.config.output_settings
            widget.update_settings(settings.mumble_settings if server == 'mumble' else settings.webrtc_settings)
            widget.set_server_running(False)
        widget.finish_uninstall(cleanup_pending=not success)
        if not success:
            QMessageBox.critical(self, 'Uninstall Failed', error)
        else:
            self._statusBar.showMessage('Server uninstalled and its settings reset.', 5000)
        self._sync_speaker_target_languages()

    def _on_uninstall_thread_finished(self) -> None:
        self._uninstall_server = None
        self._refresh_server_management()
        self._close_when_ready()

    def _handle_output_method_changed(self, _method: str) -> None:
        self._output_servers.cancel_start()
        if self._controller.is_active():
            self._stop_servers_after_service = True
            self.audio_tab_widget.output_method.setEnabled(False)
            self._controller.stop_service()
            self.audio_tab_widget.output_method.setEnabled(False)
        else:
            self._output_servers.stop_servers()
        self._sync_speaker_target_languages()

    def _handle_service_stopped(self) -> None:
        if self._stop_servers_after_service:
            self._stop_servers_after_service = False
            self._output_servers.stop_servers()
        self._refresh_server_management()
        if self._closing:
            self.close()

    def _close_when_ready(self) -> None:
        if self._closing and not self._controller.is_active() and not self._maintenance_active():
            self.close()

    def _reset_preparation(self, *_args) -> None:
        if self._preparing_service:
            self._preparing_service = False
            self._output_servers.cancel_start()
            self.start_button_signal.emit(True)
            self.stop_button_signal.emit(False)
            self._refresh_server_management()

    def _handle_service_error(self, message: str) -> None:
        QMessageBox.critical(self, 'Audio Service Error', message)

    def _handle_output_server_error(self, title: str, message: str) -> None:
        self._reset_preparation()
        QMessageBox.critical(self, title, message)

    def _handle_output_server_warning(self, title: str, message: str) -> None:
        self._reset_preparation()
        QMessageBox.warning(self, title, message)

    def _start_audio_service(self, config: UserConfig, hub) -> None:
        self._starting_service = True
        worker = self._startup_worker = ServiceStartupWorker(self._controller, config, hub)
        self._startup_thread = run_in_thread(self, worker, worker.run, worker.finished)
        self._startup_thread.finished.connect(self._on_audio_setup_finished)

    def _on_audio_setup_finished(self) -> None:
        self._starting_service = False
        self._preparing_service = False
        self._refresh_server_management()
        if self._closing:
            self.close()

    def _get_active_target_languages(self) -> set[str]:
        """All currently checked target languages of the active translator provider."""
        return self.translator_tab_widget.active_provider_widget().active_target_languages()

    def _handle_start_button(self):
        """Prepares the output server (if needed) and starts the translation service."""
        if self._maintenance_active() or self._closing:
            QMessageBox.warning(self, 'Server Busy', 'Wait until server installation or removal finishes.')
            return
        try:
            self.live_output_dashboard.clear_transcripts()
            current_config = self._collect_config_data()
            validate_audio_config(current_config, self._get_active_target_languages())
            self._preparing_service = True
            self.start_button_signal.emit(False)
            self.stop_button_signal.emit(True)
            self._output_servers.start_translation(
                current_config,
                self._get_active_target_languages(),
                self._start_audio_service,
            )
        except Exception as e:
            self._reset_preparation()
            QMessageBox.warning(self, 'Validation Error', str(e))

    def _handle_manual_mumble_start(self):
        if self._maintenance_active() or self._closing:
            QMessageBox.warning(self, 'Server Busy', 'Wait until server installation or removal finishes.')
            return
        self._output_servers.start_mumble_server()

    def _handle_manual_webrtc_start(self):
        """Handles manual server start from the WebRTC widget button."""
        if self._maintenance_active() or self._closing:
            QMessageBox.warning(self, 'Server Busy', 'Wait until server installation or removal finishes.')
            return
        if self._original_source_language() is not None:
            try:
                validate_audio_config(self._collect_config_data(), self._get_active_target_languages())
            except ValueError as error:
                QMessageBox.warning(self, 'Audio Settings', str(error))
                return
        self._output_servers.start_webrtc_server(
            self.audio_tab_widget.webrtc_widget.get_settings(),
            self._get_active_target_languages(),
            self._original_source_language(),
        )

    def _handle_stop_button(self):
        """Delegates service stop to the controller."""
        if self._starting_service:
            self._controller.cancel_startup()
            return
        if self._preparing_service:
            self._reset_preparation()
            self._output_servers.stop_servers()
        else:
            self._controller.stop_service()

    def closeEvent(self, event):
        """Handles graceful shutdown when the main window is closed."""
        LOGGER.info('Application closing. Initiating graceful shutdown.')
        if self._starting_service:
            # Cancel the startup once; _on_audio_setup_finished() closes the window afterwards.
            if not self._closing:
                self._closing = True
                self._controller.cancel_startup()
            event.ignore()
            return
        self.stop_action.setEnabled(False)
        if self._maintenance_active():
            self._closing = True
            self._refresh_server_management()
            event.ignore()
            return
        if self._controller.is_active():
            self._closing = True
            event.ignore()
            self._controller.stop_service()
            return
        self._output_servers.stop_servers()
        if (
            self._mumble_server_controller.has_active_resources()
            or self._webrtc_server_controller.has_active_resources()
        ):
            self._closing = True
            event.ignore()
            return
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
