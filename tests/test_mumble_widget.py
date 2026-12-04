import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from config.config_manager import ConfigManager
from gui.mumble_widget import MumbleWidget


class TestMumbleWidget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patchers = (
            patch('gui.mumble_widget.ConfigManager.get_app_config_dir', return_value=Path('/tmp')),
            patch('gui.mumble_widget.uninstall_pending_path', return_value=Path('/tmp/no-pending-uninstall')),
            patch.object(MumbleWidget, '_is_murmur_installed', return_value=False),
            patch('gui.mumble_widget.firewall_rules_exist', return_value=False),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_shared_port_setting_is_loaded_and_editable_in_both_modes(self):
        settings = ConfigManager.create_user_config({}).output_settings.mumble_settings
        settings.port = 64800
        widget = MumbleWidget(settings)

        self.assertEqual(widget.mumble_port.value(), 64800)
        self.assertEqual(widget.get_settings(None).port, 64800)
        self.assertEqual(widget.mumble_port.parentWidget().title(), 'Mumble Server')

        widget._custom_server_checkbox.setChecked(True)
        widget.mumble_port.setValue(64801)
        self.assertEqual(widget.get_settings(None).port, 64801)

        widget.set_server_running(True)
        self.assertFalse(widget.mumble_port.isEnabled())
        widget.set_server_running(False)
        self.assertTrue(widget.mumble_port.isEnabled())
