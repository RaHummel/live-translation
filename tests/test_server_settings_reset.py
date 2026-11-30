import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from config.config_manager import ConfigManager


class TestServerSettingsReset(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'config.json'
        patcher = patch.object(ConfigManager, '_get_config_path', return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manager = ConfigManager()
        self.manager.config = ConfigManager.create_user_config(
            {
                'theme': 'dark',
                'input_settings': {'input_device': 'my microphone'},
                'output_settings': {
                    'mumble_settings': {
                        'ip_address': 'server.example',
                        'port': 1234,
                        'use_custom_server': True,
                        'superuser_password': 'old-password',
                        'language_channel_mapping': {'de': 'German'},
                    },
                    'webrtc_settings': {'web_port': 9123, 'host_ip': '192.0.2.1', 'hostname': 'old.example'},
                },
            }
        )
        self.manager.store_config(self.manager.config)

    def test_reset_each_server_preserves_all_other_settings_on_disk_and_in_memory(self):
        for server in ('mumble', 'webrtc'):
            with self.subTest(server=server):
                original = self.manager.load_config()
                self.manager.config = deepcopy(original)
                field = f'{server}_settings'
                expected = asdict(original)
                defaults = ConfigManager.create_user_config({})
                expected['output_settings'][field] = asdict(getattr(defaults.output_settings, field))
                self.manager.reset_server_settings(server)
                self.assertEqual(asdict(self.manager.config), expected)
                self.assertEqual(json.loads(self.path.read_text()), expected)
                self.manager.store_config(original)

    def test_reset_does_not_persist_unrelated_unsaved_memory_changes(self):
        self.manager.config.theme = 'light'
        self.manager.reset_server_settings('mumble')
        self.assertEqual(self.manager.config.theme, 'light')
        self.assertEqual(json.loads(self.path.read_text())['theme'], 'dark')

    def test_save_failure_still_clears_password_in_memory(self):
        with (
            patch.object(self.manager, '_store_json', side_effect=PermissionError('read only')),
            self.assertRaises(PermissionError),
        ):
            self.manager.reset_server_settings('mumble')
        self.assertIsNone(self.manager.config.output_settings.mumble_settings.superuser_password)
        self.assertEqual(
            json.loads(self.path.read_text())['output_settings']['mumble_settings']['superuser_password'],
            'old-password',
        )

    def test_broken_existing_file_is_not_silently_overwritten(self):
        self.path.write_text('{invalid')
        with self.assertRaises(ValueError):
            self.manager.reset_server_settings('mumble')
        self.assertEqual(self.path.read_text(), '{invalid')

    def test_unknown_and_unrelated_raw_settings_are_preserved(self):
        raw = json.loads(self.path.read_text())
        raw['extra_setting'] = {'value': 42}
        raw['output_settings']['other_backend'] = {'enabled': True}
        raw['output_settings']['webrtc_settings']['host_ip'] = ' 192.0.2.1 '
        self.path.write_text(json.dumps(raw))
        expected = raw.copy()
        expected['output_settings']['mumble_settings'] = asdict(
            ConfigManager.create_user_config({}).output_settings.mumble_settings
        )
        self.manager.reset_server_settings('mumble')
        self.assertEqual(json.loads(self.path.read_text()), expected)

    def test_write_failure_preserves_existing_file_and_removes_temporary_file(self):
        original = self.path.read_text()
        with patch('config.config_manager.os.replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.manager.reset_server_settings('mumble')
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_missing_file_can_be_created_with_reset_settings(self):
        self.path.unlink()
        self.manager.reset_server_settings('mumble')
        self.assertIsNone(json.loads(self.path.read_text())['output_settings']['mumble_settings']['superuser_password'])
