import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from servers.uninstaller import ServerUninstaller, windows_mumble_uninstall_command


class TestServerUninstaller(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app_dir = Path(temporary.name)
        self.directory = self.app_dir / 'murmur'
        self.directory.mkdir()
        (self.directory / 'murmur.sqlite').write_text('database')

    @patch('servers.uninstaller.sys.platform', 'darwin')
    def test_removes_mumble_data_and_certificates_only(self):
        certificates = self.directory / 'certs'
        certificates.mkdir()
        (certificates / 'admin_key.pem').write_text('key')
        other = self.app_dir / 'config.json'
        other.write_text('other settings')
        ServerUninstaller('mumble', self.app_dir)._uninstall()
        self.assertFalse(self.directory.exists())
        self.assertEqual(other.read_text(), 'other settings')

    def test_removes_webrtc_data_only(self):
        directory = self.app_dir / 'mediamtx'
        directory.mkdir()
        for name in ('mediamtx', 'mediamtx.yml', 'mediamtx.log', 'LICENSE'):
            (directory / name).write_text(name)
        ServerUninstaller('webrtc', self.app_dir)._uninstall()
        self.assertFalse(directory.exists())
        self.assertTrue(self.directory.exists())

    def test_missing_directory_is_successful(self):
        result = MagicMock()
        worker = ServerUninstaller('webrtc', self.app_dir)
        worker.finished.connect(result)
        worker.run()
        result.assert_called_once_with(True, '')

    @patch('servers.uninstaller.shutil.rmtree', side_effect=PermissionError('file locked'))
    @patch('servers.uninstaller.sys.platform', 'darwin')
    def test_removal_error_is_reported(self, _remove):
        result = MagicMock()
        worker = ServerUninstaller('mumble', self.app_dir)
        worker.finished.connect(result)
        worker.run()
        self.assertFalse(result.call_args.args[0])
        self.assertIn('file locked', result.call_args.args[1])
        self.assertIn('incomplete', result.call_args.args[1])


class TestWindowsUninstallRegistry(unittest.TestCase):
    def setUp(self):
        platform_patch = patch('servers.uninstaller.sys.platform', 'win32')
        platform_patch.start()
        self.addCleanup(platform_patch.stop)
        self.registry = MagicMock()
        self.registry.KEY_READ = 1
        self.registry.KEY_WOW64_64KEY = 2
        self.registry.KEY_WOW64_32KEY = 4
        self.registry.HKEY_LOCAL_MACHINE = 'machine'
        self.registry.HKEY_CURRENT_USER = 'user'
        self.root = MagicMock()
        self.root.__enter__.return_value = self.root
        self.entries = {}

        def open_key(parent, name, *_args):
            if parent in ('machine', 'user'):
                if parent == 'machine':
                    return self.root
                raise FileNotFoundError(name)
            key = MagicMock()
            key.__enter__.return_value = name
            return key

        def value(key, name):
            if name not in self.entries[key]:
                raise FileNotFoundError(name)
            return self.entries[key][name], 1

        self.registry.OpenKey.side_effect = open_key
        self.registry.QueryInfoKey.side_effect = lambda _root: (len(self.entries), 0, 0)
        self.registry.EnumKey.side_effect = lambda _root, index: list(self.entries)[index]
        self.registry.QueryValueEx.side_effect = value
        self.module_patch = patch.dict('sys.modules', {'winreg': self.registry})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    def test_does_not_select_mumble_client_or_unrelated_product(self):
        self.entries = {
            'client': {'DisplayName': 'Mumble', 'Publisher': 'Mumble VoIP', 'WindowsInstaller': 1},
            'unrelated': {'DisplayName': 'Mumble Server', 'Publisher': 'Other', 'WindowsInstaller': 1},
        }
        self.assertIsNone(windows_mumble_uninstall_command())

    @patch.dict('os.environ', {'SYSTEMROOT': '/Windows'})
    def test_prefers_official_bundle_and_ignores_registered_arguments(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / 'mumble_server-1.5.939.x64.exe'
            executable.touch()
            code = '{12345678-1234-1234-1234-123456789012}'
            self.entries[code] = {'DisplayName': 'Mumble Server', 'Publisher': 'Mumble VoIP', 'WindowsInstaller': 1}
            self.entries['bundle'] = {
                'DisplayName': 'Mumble Server',
                'BundleUpgradeCode': ['{03E9476F-0F75-4661-BFC9-A9DAEB23D3A0}'],
                'UninstallString': f'"{executable}" /modify ignored-arguments',
            }
            self.assertEqual(windows_mumble_uninstall_command(), (str(executable), '/uninstall /quiet /norestart'))

    def test_missing_cached_bundle_is_an_explicit_error(self):
        self.entries['bundle'] = {
            'DisplayName': 'Mumble Server',
            'BundleUpgradeCode': ['{03E9476F-0F75-4661-BFC9-A9DAEB23D3A0}'],
            'UninstallString': '"/missing/mumble_server-1.5.x64.exe" /uninstall',
        }
        with self.assertRaisesRegex(RuntimeError, 'missing or invalid'):
            windows_mumble_uninstall_command()

    def test_registry_access_errors_are_not_hidden(self):
        self.registry.OpenKey.side_effect = PermissionError('registry denied')
        with self.assertRaises(PermissionError):
            windows_mumble_uninstall_command()
