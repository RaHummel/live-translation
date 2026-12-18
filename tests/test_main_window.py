import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QCheckBox, QDialog

from config.config_manager import ConfigManager
from config.model.config_models import SegmentationSettings
from constants import OutputMethod
from gui.advanced_settings_dialog import AdvancedSettings


class TestMainWindowAdvancedSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        config_dir_patch = patch.object(ConfigManager, 'get_app_config_dir', return_value=Path(tmp_dir.name))
        config_dir_patch.start()
        self.addCleanup(config_dir_patch.stop)
        for target in (
            'gui.aws_widget.AWSWidget._credentials_ok',
            'gui.main_window.MainWindow._apply_theme',
            'gui.main_window.OutputServerCoordinator.start_mumble_server',
            'gui.main_window.OutputServerCoordinator.start_webrtc_server',
        ):
            patcher = patch(target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)

        # Firewall checks spawn netsh-backed QThreads for every window.
        for target in (
            'gui.mumble_widget.MumbleWidget._update_firewall_button',
            'gui.webrtc_widget.WebRTCWidget._update_firewall_button',
        ):
            patcher = patch(target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)

        # These tests cover window behavior, not the size of the voice catalog.
        from constants.voices import TRANSLATOR

        small_voice_catalog = {
            provider: {
                engine: {'en-US': voices['en-US'] if 'en-US' in voices else next(iter(voices.values()))}
                for engine, voices in engines.items()
            }
            for provider, engines in TRANSLATOR.items()
        }
        voice_catalog_patch = patch('gui.base_translator_widget.TRANSLATOR', small_voice_catalog)
        voice_catalog_patch.start()
        self.addCleanup(voice_catalog_patch.stop)

    def _window(self, raw_config: dict):
        from gui.main_window import MainWindow

        manager = ConfigManager()
        manager.config = ConfigManager.create_user_config(raw_config)
        window = MainWindow(manager)
        window._current_theme = 'light'
        self.addCleanup(window.deleteLater)
        return window

    def test_startup_starts_only_selected_installed_local_server(self):
        for method in (OutputMethod.SPEAKER, OutputMethod.MUMBLE, OutputMethod.WEBRTC):
            for installed in (False, True):
                for custom_mumble in (False, True):
                    with (
                        self.subTest(method=method, installed=installed, custom_mumble=custom_mumble),
                        patch('gui.main_window.MumbleServerController.is_installed', return_value=installed),
                        patch('gui.main_window.WebRTCServerController.is_installed', return_value=installed),
                        patch('gui.main_window.OutputServerCoordinator.start_mumble_server') as start_mumble,
                        patch('gui.main_window.OutputServerCoordinator.start_webrtc_server') as start_webrtc,
                        patch('gui.main_window.TranslationController.start_service') as start_service,
                    ):
                        window = self._window(
                            {
                                'output_settings': {
                                    'output_method': method,
                                    'mumble_settings': {'use_custom_server': custom_mumble},
                                    'webrtc_settings': {
                                        'web_port': 9001,
                                        'host_ip': '192.168.1.10',
                                        'hostname': 'translation.local',
                                    },
                                },
                                'translator_settings': {
                                    'translator': 'aws',
                                    'aws_settings': {
                                        'source_language': 'de-DE',
                                        'target_languages': {'en-US': {'voice_id': 'Joanna'}},
                                    },
                                },
                            }
                        )

                        if method == OutputMethod.MUMBLE and installed and not custom_mumble:
                            start_mumble.assert_called_once_with()
                        else:
                            start_mumble.assert_not_called()
                        if method == OutputMethod.WEBRTC and installed:
                            start_webrtc.assert_called_once_with(
                                window.audio_tab_widget.webrtc_widget.get_settings(),
                                {'en-US'},
                                'de-DE',
                            )
                            self.assertEqual(start_webrtc.call_args[0][0].web_port, 9001)
                            self.assertEqual(start_webrtc.call_args[0][0].host_ip, '192.168.1.10')
                            self.assertEqual(start_webrtc.call_args[0][0].hostname, 'translation.local')
                        else:
                            start_webrtc.assert_not_called()
                        start_service.assert_not_called()
                        self.assertFalse(window._preparing_service)

    def test_startup_webrtc_without_original_audio_or_target_languages(self):
        with (
            patch('gui.main_window.WebRTCServerController.is_installed', return_value=True),
            patch('gui.main_window.OutputServerCoordinator.start_webrtc_server') as start_webrtc,
        ):
            window = self._window(
                {
                    'output_settings': {'output_method': OutputMethod.WEBRTC, 'include_source_audio': False},
                    'translator_settings': {'translator': 'aws', 'aws_settings': {'target_languages': {}}},
                }
            )

        start_webrtc.assert_called_once_with(window.audio_tab_widget.webrtc_widget.get_settings(), set(), None)

    def test_collect_keeps_config_only_endpointing_sensitivity(self):
        window = self._window({'translator_settings': {'google_settings': {'endpointing_sensitivity': 'supershort'}}})

        config = window._collect_config_data()

        self.assertEqual(config.translator_settings.google_settings.endpointing_sensitivity, 'supershort')

    def test_automatic_input_is_collected_without_resolving_or_persisting(self):
        window = self._window({})
        self.assertIsNone(window._advanced_settings.input_sample_rate)
        config = window._collect_config_data()
        self.assertIsNone(config.input_settings.input_sample_rate)
        self.assertIsNone(config.output_settings.output_sample_rate)
        window._config_manager.store_config(config)
        saved = json.loads(window._config_manager._config_path.read_text())
        self.assertIsNone(saved['input_settings']['input_sample_rate'])

    def test_audio_startup_runs_off_gui_thread_and_finishes_preparation(self):
        window = self._window({})
        window._preparing_service = True
        captured = []
        main_thread = threading.get_ident()
        config = window._collect_config_data()

        def start_service(runtime, hub):
            captured.append((threading.get_ident(), runtime, hub))

        with patch.object(window._controller, 'start_service', side_effect=start_service):
            window._start_audio_service(config, None)
            self.assertTrue(window._starting_service)
            deadline = time.monotonic() + 3
            while window._starting_service and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.001)
        self.assertFalse(window._starting_service)
        self.assertFalse(window._preparing_service)
        self.assertEqual(len(captured), 1)
        self.assertNotEqual(captured[0][0], main_thread)
        self.assertIs(captured[0][1], config)
        self.assertIsNone(config.input_settings.input_sample_rate)

    def test_stop_and_close_during_startup_cancel_once_and_close_afterwards(self):
        window = self._window({})
        window._starting_service = True
        with (
            patch.object(window._controller, 'cancel_startup') as cancel,
            patch.object(window._controller, 'stop_service') as stop,
        ):
            window._handle_stop_button()
            cancel.assert_called_once()
            event = MagicMock()
            window.closeEvent(event)
            window.closeEvent(event)
            self.assertEqual(cancel.call_count, 2)
            self.assertEqual(event.ignore.call_count, 2)
            stop.assert_not_called()
            self.assertTrue(window._closing)
            with patch.object(window, 'close') as close:
                window._on_audio_setup_finished()
            close.assert_called_once()
        self.assertFalse(window._starting_service)

    def test_early_start_accepts_auto_for_original_only_without_device_probe(self):
        window = self._window(
            {
                'output_settings': {'output_method': OutputMethod.WEBRTC},
                'translator_settings': {
                    'translator': 'aws',
                    'aws_settings': {'source_language': 'de-DE', 'target_languages': {}},
                },
            }
        )
        with (
            patch.object(window._output_servers, 'start_translation') as prepare,
            patch('gui.main_window.QMessageBox.warning') as warning,
            patch('utils.audio_devices.sounddevice.check_input_settings') as probe,
        ):
            window._handle_start_button()
        warning.assert_not_called()
        probe.assert_not_called()
        self.assertIsNone(prepare.call_args.args[0].input_settings.input_sample_rate)
        self.assertTrue(window._preparing_service)

    def test_collect_uses_advanced_settings(self):
        window = self._window({})
        window._advanced_settings = AdvancedSettings(
            input_sample_rate=48000,
            output_sample_rate=8000,
            chunk_len=512,
            include_source_audio=False,
            segmentation=SegmentationSettings(min_segment_words=6, max_segment_words=18),
        )

        config = window._collect_config_data()

        self.assertEqual(config.input_settings.input_sample_rate, 48000)
        self.assertEqual(config.input_settings.input_channels, 1)
        self.assertEqual(config.output_settings.output_sample_rate, 8000)
        self.assertEqual(config.output_settings.chunk_len, 512)
        self.assertFalse(config.output_settings.include_source_audio)
        self.assertEqual(config.translator_settings.segmentation.min_segment_words, 6)
        self.assertEqual(config.translator_settings.segmentation.max_segment_words, 18)

    def test_accepted_dialog_replaces_advanced_settings(self):
        window = self._window({})
        new_settings = AdvancedSettings(chunk_len=2048)

        with patch('gui.main_window.AdvancedSettingsDialog') as dialog_cls:
            dialog_cls.DialogCode = QDialog.DialogCode
            dialog_cls.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_cls.return_value.get_settings.return_value = new_settings
            window.translator_tab_widget.advanced_settings_button.click()

        self.assertEqual(window._advanced_settings, new_settings)

    def test_advanced_settings_locked_while_running(self):
        window = self._window({})

        window.start_button_signal.emit(False)

        self.assertFalse(window.advanced_settings_action.isEnabled())
        self.assertFalse(window.translator_tab_widget.advanced_settings_button.isEnabled())

        window.start_button_signal.emit(True)

        self.assertTrue(window.advanced_settings_action.isEnabled())
        self.assertTrue(window.translator_tab_widget.advanced_settings_button.isEnabled())

    def test_load_config_populates_gui_and_hidden_settings(self):
        window = self._window({})
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        file_path = Path(tmp_dir.name) / 'other.json'
        file_path.write_text(
            json.dumps(
                {
                    'output_settings': {'output_method': 'mumble', 'chunk_len': 2048},
                    'translator_settings': {
                        'translator': 'google',
                        'google_settings': {'endpointing_sensitivity': 'standard'},
                        'segmentation': {'min_segment_words': 7},
                    },
                }
            )
        )

        with patch('gui.main_window.QFileDialog.getOpenFileName', return_value=(str(file_path), '')):
            window.load_action.trigger()

        self.assertEqual(window.status_label.text(), 'Status: Config Loaded')
        self.assertEqual(window.audio_tab_widget.output_method.currentText(), 'mumble')
        self.assertEqual(window.translator_tab_widget.translator_select.currentText(), 'google')
        config = window._collect_config_data()
        self.assertEqual(config.output_settings.chunk_len, 2048)
        self.assertEqual(config.translator_settings.google_settings.endpointing_sensitivity, 'standard')
        self.assertEqual(config.translator_settings.segmentation.min_segment_words, 7)

    def test_load_config_shows_error_for_broken_file(self):
        window = self._window({})
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        file_path = Path(tmp_dir.name) / 'broken.json'
        file_path.write_text('{broken')

        with (
            patch('gui.main_window.QFileDialog.getOpenFileName', return_value=(str(file_path), '')),
            patch('gui.main_window.QMessageBox.critical') as critical,
        ):
            window.load_action.trigger()

        critical.assert_called_once()
        self.assertEqual(window.status_label.text(), 'Status: Config Error')

    def test_target_language_toggle_updates_webrtc_channels(self):
        window = self._window({})
        widget = window.translator_tab_widget.aws_tab_widget
        window.translator_tab_widget.translator_select.setCurrentText('aws')
        lang, checkbox = next(iter(widget.target_lang_checkboxes.items()))

        with patch.object(window._webrtc_server_controller, 'set_channels') as set_channels:
            checkbox.setChecked(not checkbox.isChecked())

        set_channels.assert_called()
        self.assertEqual(set_channels.call_args[0][0], window._get_active_target_languages())
        self.assertEqual(lang in set_channels.call_args[0][0], checkbox.isChecked())

    def test_changing_output_method_stops_both_embedded_servers(self):
        methods = (OutputMethod.SPEAKER, OutputMethod.MUMBLE, OutputMethod.WEBRTC)
        for old_method in methods:
            for new_method in methods:
                if old_method == new_method:
                    continue
                with self.subTest(old_method=old_method, new_method=new_method):
                    window = self._window({'output_settings': {'output_method': old_method}})
                    with (
                        patch.object(window._mumble_server_controller, 'stop') as stop_mumble,
                        patch.object(window._webrtc_server_controller, 'stop') as stop_webrtc,
                    ):
                        window.audio_tab_widget.output_method.setCurrentText(new_method)

                    stop_mumble.assert_called_once_with()
                    stop_webrtc.assert_called_once_with()

    def test_unchanged_output_method_does_not_stop_servers(self):
        window = self._window({'output_settings': {'output_method': OutputMethod.MUMBLE}})
        with (
            patch.object(window._mumble_server_controller, 'stop') as stop_mumble,
            patch.object(window._webrtc_server_controller, 'stop') as stop_webrtc,
        ):
            window.audio_tab_widget.output_method.setCurrentText(OutputMethod.MUMBLE)

        stop_mumble.assert_not_called()
        stop_webrtc.assert_not_called()

    def test_loading_different_output_method_stops_servers(self):
        window = self._window({'output_settings': {'output_method': OutputMethod.MUMBLE}})
        config = ConfigManager.create_user_config({'output_settings': {'output_method': OutputMethod.WEBRTC}})

        with (
            patch.object(window._mumble_server_controller, 'stop') as stop_mumble,
            patch.object(window._webrtc_server_controller, 'stop') as stop_webrtc,
        ):
            window._populate_config_data(config)

        stop_mumble.assert_called_once_with()
        stop_webrtc.assert_called_once_with()

    def test_original_audio_setting_roundtrips_and_is_inactive_for_speaker(self):
        window = self._window({'output_settings': {'output_method': 'webrtc', 'include_source_audio': True}})
        self.assertTrue(window._advanced_settings.include_source_audio)
        self.assertFalse(
            any(
                checkbox.text() == 'Include original microphone audio'
                for checkbox in window.audio_tab_widget.findChildren(QCheckBox)
            )
        )
        self.assertTrue(window._collect_config_data().output_settings.include_source_audio)
        window.audio_tab_widget.output_method.setCurrentText('speaker')
        self.assertIsNone(window._original_source_language())
        self.assertTrue(window._advanced_settings.include_source_audio)

    def test_original_only_mode_has_its_own_start_label(self):
        window = self._window(
            {
                'output_settings': {'output_method': 'webrtc', 'include_source_audio': True},
                'translator_settings': {'translator': 'aws', 'aws_settings': {'target_languages': {}}},
            }
        )
        self.assertEqual(window.start_action.text(), 'Start Original Audio')
        disabled_settings = replace(window._advanced_settings, include_source_audio=False)
        with patch('gui.main_window.AdvancedSettingsDialog') as dialog_cls:
            dialog_cls.DialogCode = QDialog.DialogCode
            dialog_cls.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_cls.return_value.get_settings.return_value = disabled_settings
            window.advanced_settings_action.trigger()
        self.assertEqual(window.start_action.text(), 'Start Translation')
        self.assertFalse(window._collect_config_data().output_settings.include_source_audio)
        self.assertNotIn('original', [code for code, _name in window._webrtc_server_controller._channels])

    def test_cancelled_advanced_settings_keeps_original_audio_enabled(self):
        window = self._window({'output_settings': {'output_method': 'webrtc'}})
        with patch('gui.main_window.AdvancedSettingsDialog') as dialog_cls:
            dialog_cls.DialogCode = QDialog.DialogCode
            dialog_cls.return_value.exec.return_value = QDialog.DialogCode.Rejected
            window.advanced_settings_action.trigger()
            dialog_cls.return_value.get_settings.assert_not_called()
        self.assertTrue(window._advanced_settings.include_source_audio)
        self.assertTrue(window._collect_config_data().output_settings.include_source_audio)

    def test_loading_disabled_original_audio_updates_advanced_settings(self):
        window = self._window({'output_settings': {'output_method': 'webrtc'}})
        config = ConfigManager.create_user_config(
            {'output_settings': {'output_method': 'webrtc', 'include_source_audio': False}}
        )
        window._populate_config_data(config)
        self.assertFalse(window._advanced_settings.include_source_audio)
        self.assertIsNone(window._original_source_language())
        self.assertFalse(window._collect_config_data().output_settings.include_source_audio)

    def test_source_and_language_settings_locked_until_stop(self):
        window = self._window({'output_settings': {'output_method': 'webrtc'}})
        window.start_button_signal.emit(False)
        self.assertFalse(window.advanced_settings_action.isEnabled())
        self.assertFalse(window.audio_tab_widget.input_device.isEnabled())
        self.assertFalse(window.translator_tab_widget.translator_select.isEnabled())
        self.assertFalse(window.translator_tab_widget.translator_stacked.isEnabled())
        self.assertFalse(window.load_action.isEnabled())
        window.start_button_signal.emit(True)
        self.assertTrue(window.advanced_settings_action.isEnabled())
        self.assertTrue(window.translator_tab_widget.translator_stacked.isEnabled())

    def test_output_switch_stops_audio_before_servers(self):
        window = self._window({'output_settings': {'output_method': 'webrtc'}})
        with (
            patch.object(window._controller, 'is_active', return_value=True),
            patch.object(window._controller, 'stop_service') as stop_audio,
            patch.object(window._output_servers, 'stop_servers') as stop_servers,
        ):
            window.audio_tab_widget.output_method.setCurrentText('mumble')
            stop_audio.assert_called_once()
            stop_servers.assert_not_called()
            window._controller.service_stopped.emit()
            stop_servers.assert_called_once()

    def test_close_waits_for_audio_cleanup(self):
        window = self._window({'output_settings': {'output_method': 'webrtc'}})
        from unittest.mock import MagicMock

        event = MagicMock()
        with (
            patch.object(window._controller, 'is_active', return_value=True),
            patch.object(window._controller, 'stop_service') as stop_audio,
            patch.object(window._output_servers, 'stop_servers') as stop_servers,
        ):
            window.closeEvent(event)
            event.ignore.assert_called_once()
            event.accept.assert_not_called()
            stop_audio.assert_called_once()
            stop_servers.assert_not_called()
