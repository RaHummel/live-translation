import json
import os
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from config.config_manager import ConfigManager
from constants import MEDIAMTX_BINARY, MURMUR_BINARY
from servers.uninstaller import uninstall_pending_path


class TestServerUninstallUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app_dir = Path(temporary.name)
        for patcher in (
            patch.object(ConfigManager, 'get_app_config_dir', return_value=self.app_dir),
            patch('gui.aws_widget.AWSWidget._credentials_ok', return_value=None),
            patch('gui.main_window.MainWindow._apply_theme', return_value=None),
            patch('gui.mumble_widget.sys.platform', 'darwin'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        from gui.main_window import MainWindow

        self.manager = ConfigManager()
        self.manager.config = ConfigManager.create_user_config(
            {
                'theme': 'dark',
                'output_settings': {
                    'mumble_settings': {
                        'superuser_password': 'old-secret',
                        'language_channel_mapping': {'de': 'German'},
                    },
                    'webrtc_settings': {'web_port': 9123, 'host_ip': '192.0.2.1', 'hostname': 'old.example'},
                },
            }
        )
        self.manager.store_config(self.manager.config)
        for name, binary in (('murmur', MURMUR_BINARY), ('mediamtx', MEDIAMTX_BINARY)):
            directory = self.app_dir / name
            directory.mkdir()
            (directory / binary).touch()
        self.window = MainWindow(self.manager)
        self.addCleanup(self.window.deleteLater)

    def _wait_for_uninstall(self):
        deadline = time.monotonic() + 5
        while self.window._maintenance_active() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertFalse(self.window._maintenance_active())

    def test_installed_buttons_request_uninstall_instead_of_downloading(self):
        for widget in (self.window.audio_tab_widget.mumble_widget, self.window.audio_tab_widget.webrtc_widget):
            with self.subTest(widget=type(widget).__name__):
                self.assertIn('Uninstall', widget._install_btn.text())
                self.assertTrue(widget._install_btn.isEnabled())
                with patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
                    widget._install_btn.click()
                self.assertFalse(self.window._maintenance_active())

    def test_install_button_returns_to_uninstall_after_install_thread_finishes(self):
        class Installer(QObject):
            progress = Signal(int)
            finished = Signal(bool, str)

            def __init__(self, directory):
                super().__init__()
                self.directory = directory

            def run(self):
                self.directory.mkdir()
                binary = MURMUR_BINARY if self.directory.name == 'murmur' else MEDIAMTX_BINARY
                (self.directory / binary).touch()
                self.finished.emit(True, '')

        for directory_name, binary, widget, installer_name in (
            ('murmur', MURMUR_BINARY, self.window.audio_tab_widget.mumble_widget, 'gui.mumble_widget.MumbleInstaller'),
            (
                'mediamtx',
                MEDIAMTX_BINARY,
                self.window.audio_tab_widget.webrtc_widget,
                'gui.webrtc_widget.MediaMTXInstaller',
            ),
        ):
            with self.subTest(directory=directory_name):
                directory = self.app_dir / directory_name
                (directory / binary).unlink()
                directory.rmdir()
                self.window._refresh_server_management()
                self.assertIn('Install ', widget._install_btn.text())
                with patch(installer_name, Installer):
                    widget._install_btn.click()
                    self.assertTrue(widget.installing)
                    self._wait_for_uninstall()
                self.assertIn('Uninstall ', widget._install_btn.text())
                self.assertTrue(widget._install_btn.isEnabled())

    def test_confirmation_cancellation_keeps_files_and_password(self):
        with patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
            self.window._handle_uninstall_server('mumble')
        self.assertTrue((self.app_dir / 'murmur').exists())
        self.assertEqual(self.manager.config.output_settings.mumble_settings.superuser_password, 'old-secret')

    def test_lifecycle_and_translation_states_block_uninstall(self):
        controller = self.window._mumble_server_controller
        for state in ('running', 'starting', 'channels', 'preparing', 'translation', 'maintenance'):
            with self.subTest(state=state):
                controller._process = None
                controller._start_threads.clear()
                controller._channel_tasks = 0
                self.window._preparing_service = False
                self.window._controller._active = False
                self.window._uninstall_server = None
                if state == 'running':
                    controller._process = MagicMock()
                    controller._process.poll.return_value = None
                elif state == 'starting':
                    controller._start_threads.add(MagicMock())
                elif state == 'channels':
                    controller._channel_tasks = 1
                elif state == 'preparing':
                    self.window._preparing_service = True
                elif state == 'translation':
                    self.window._controller._active = True
                else:
                    self.window._uninstall_server = 'webrtc'
                self.window._refresh_server_management()
                self.assertFalse(self.window.audio_tab_widget.mumble_widget._install_btn.isEnabled())
                with (
                    patch('gui.main_window.QMessageBox.warning') as warning,
                    patch('gui.main_window.QMessageBox.question') as confirmation,
                ):
                    self.window._handle_uninstall_server('mumble')
                    warning.assert_called_once()
                    confirmation.assert_not_called()
        self.window._uninstall_server = None

    def test_partial_webrtc_process_blocks_uninstall(self):
        controller = self.window._webrtc_server_controller
        controller._process = MagicMock()
        controller._process.poll.return_value = None
        self.assertFalse(controller.is_running())
        self.window._refresh_server_management()
        self.assertFalse(self.window.audio_tab_widget.webrtc_widget._install_btn.isEnabled())

    def test_async_uninstall_resets_mumble_and_allows_reinstall_with_new_password(self):
        original_webrtc = asdict(self.manager.config.output_settings.webrtc_settings)
        self.window._advanced_settings.chunk_len = 999
        with (
            patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes),
            patch('gui.main_window.QMessageBox.critical') as failure,
        ):
            self.window._handle_uninstall_server('mumble')
            self.assertFalse(self.window.start_action.isEnabled())
            self.assertFalse(self.window.load_action.isEnabled())
            self.assertFalse(self.window.audio_tab_widget.webrtc_widget.isEnabled())
            self._wait_for_uninstall()
            failure.assert_not_called()
        self.assertFalse((self.app_dir / 'murmur').exists())
        widget = self.window.audio_tab_widget.mumble_widget
        self.assertEqual(widget._install_btn.text(), 'Install Mumble Server')
        self.assertTrue(self.window.start_action.isEnabled())
        self.assertEqual(self.window._advanced_settings.chunk_len, 999)
        self.assertEqual(asdict(self.manager.config.output_settings.webrtc_settings), original_webrtc)
        self.assertIsNone(self.manager.config.output_settings.mumble_settings.superuser_password)
        self.assertIsNone(self.window._mumble_server_controller._superuser_password)
        persisted = json.loads((self.app_dir / 'config.json').read_text())
        self.assertIsNone(persisted['output_settings']['mumble_settings']['superuser_password'])
        self.assertFalse(uninstall_pending_path('mumble', self.app_dir).exists())
        self.assertEqual(persisted['theme'], 'dark')
        self.assertEqual(widget.get_current_mappings(), {})
        directory = self.app_dir / 'murmur'
        directory.mkdir()
        (directory / MURMUR_BINARY).touch()
        with patch.object(self.window._mumble_server_controller, 'start') as start:
            self.window._handle_manual_mumble_start()
            new_password = start.call_args.args[0]
            self.assertNotEqual(new_password, 'old-secret')
            self.assertTrue(start.call_args.kwargs['first_init'])
            self.assertEqual(self.manager.config.output_settings.mumble_settings.superuser_password, new_password)

    def test_async_webrtc_uninstall_resets_network_fields_and_url(self):
        widget = self.window.audio_tab_widget.webrtc_widget
        widget._url = 'http://old.example'
        with patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            self.window._handle_uninstall_server('webrtc')
            self._wait_for_uninstall()
        defaults = ConfigManager.create_user_config({}).output_settings.webrtc_settings
        self.assertEqual(widget.get_settings(), defaults)
        self.assertIsNone(widget._url)
        self.assertTrue(widget._qr_btn.isHidden())
        self.assertEqual(widget._install_btn.text(), 'Install WebRTC Server')
        self.assertTrue((self.app_dir / 'murmur').exists())
        self.assertEqual(self.manager.config.output_settings.mumble_settings.superuser_password, 'old-secret')

    def test_failed_settings_save_can_retry_after_binary_was_removed(self):
        with (
            patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes),
            patch.object(self.manager, '_store_json', side_effect=PermissionError('read only')),
            patch('gui.main_window.QMessageBox.critical') as failure,
        ):
            self.window._handle_uninstall_server('mumble')
            self._wait_for_uninstall()
            failure.assert_called_once()
        widget = self.window.audio_tab_widget.mumble_widget
        self.assertFalse((self.app_dir / 'murmur').exists())
        self.assertEqual(widget._install_btn.text(), 'Uninstall Mumble Server')
        self.assertTrue(widget._install_btn.isEnabled())
        self.assertIsNone(self.manager.config.output_settings.mumble_settings.superuser_password)
        with patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            widget._install_btn.click()
            self._wait_for_uninstall()
        self.assertEqual(widget._install_btn.text(), 'Install Mumble Server')
        persisted = json.loads((self.app_dir / 'config.json').read_text())
        self.assertIsNone(persisted['output_settings']['mumble_settings']['superuser_password'])

    def test_workers_keep_window_alive_until_finished(self):
        self.window._uninstall_server = 'webrtc'
        event = MagicMock()
        self.window.closeEvent(event)
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
        with patch.object(self.window, 'close') as close:
            self.window._on_uninstall_thread_finished()
            close.assert_called_once()

    def test_cleanup_remains_available_after_restart_and_removed_binary(self):
        with (
            patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes),
            patch.object(self.manager, '_store_json', side_effect=PermissionError('read only')),
            patch('gui.main_window.QMessageBox.critical'),
        ):
            self.window._handle_uninstall_server('mumble')
            self._wait_for_uninstall()
        self.assertTrue(uninstall_pending_path('mumble', self.app_dir).exists())
        from gui.main_window import MainWindow

        self.manager = ConfigManager()
        self.window = MainWindow(self.manager)
        self.addCleanup(self.window.deleteLater)
        widget = self.window.audio_tab_widget.mumble_widget
        self.assertEqual(widget._install_btn.text(), 'Uninstall Mumble Server')
        self.assertTrue(widget._install_btn.isEnabled())
        with patch('gui.main_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            widget._install_btn.click()
            self._wait_for_uninstall()
        self.assertEqual(widget._install_btn.text(), 'Install Mumble Server')
        self.assertIsNone(self.manager.config.output_settings.mumble_settings.superuser_password)

    def test_installation_also_locks_uninstall_and_service_start(self):
        self.window.audio_tab_widget.webrtc_widget.installing = True
        self.window._refresh_server_management()
        self.assertFalse(self.window.start_action.isEnabled())
        self.assertFalse(self.window.audio_tab_widget.mumble_widget.isEnabled())
        with (
            patch('gui.main_window.QMessageBox.warning') as warning,
            patch.object(self.window._output_servers, 'start_translation') as start,
        ):
            self.window._handle_start_button()
            warning.assert_called_once()
            start.assert_not_called()
        self.window.audio_tab_widget.webrtc_widget.installing = False

    def test_state_is_rechecked_after_confirmation(self):
        def confirm(*_args):
            self.window._preparing_service = True
            return QMessageBox.StandardButton.Yes

        with (
            patch('gui.main_window.QMessageBox.question', side_effect=confirm),
            patch('gui.main_window.QMessageBox.warning') as warning,
        ):
            self.window._handle_uninstall_server('mumble')
            warning.assert_called_once()
        self.assertTrue((self.app_dir / 'murmur').exists())
