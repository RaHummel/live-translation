import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from servers.mumble.installer import MumbleInstaller


class TestMumbleInstallerAssetSelection(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.installer = MumbleInstaller(Path(temporary.name))

    @patch('servers.mumble.installer.sys.platform', 'darwin')
    @patch.object(MumbleInstaller, '_fetch_releases')
    def test_uses_latest_stable_release_with_macos_server_asset(self, fetch_releases):
        fetch_releases.return_value = [
            {
                'tag_name': 'v1.6.0-alpha2',
                'prerelease': True,
                'assets': [{'name': 'mumble_server-1.6.1001.x64.macos'}],
            },
            {
                'tag_name': 'v1.5.901',
                'prerelease': False,
                'assets': [
                    {'name': 'mumble_client-1.5.901.x64.macos'},
                    {'name': 'mumble_server-1.5.901.x64.macos'},
                ],
            },
        ]

        release = self.installer._fetch_latest_release()

        self.assertEqual(release['tag_name'], 'v1.5.901')
        fetch_releases.assert_called_once_with()

    @patch('servers.mumble.installer.sys.platform', 'darwin')
    @patch.object(MumbleInstaller, '_fetch_releases')
    def test_prefers_asset_in_latest_release(self, fetch_releases):
        release = {
            'tag_name': 'v1.5.939',
            'prerelease': False,
            'assets': [{'name': 'mumble_server-1.5.939.x64.macos'}],
        }
        fetch_releases.return_value = [release]

        self.assertIs(self.installer._fetch_latest_release(), release)
        fetch_releases.assert_called_once_with()

    @patch('servers.mumble.installer.sys.platform', 'win32')
    @patch.object(MumbleInstaller, '_fetch_releases')
    def test_selects_latest_release_with_windows_asset(self, fetch_releases):
        latest = {
            'tag_name': 'v1.5.939',
            'prerelease': False,
            'assets': [{'name': 'mumble_server-1.5.939.x64.exe'}],
        }
        fetch_releases.return_value = [latest]

        self.assertIs(self.installer._fetch_latest_release(), latest)
        fetch_releases.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
