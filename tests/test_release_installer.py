import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from servers.release_installer import _USER_AGENT, ReleaseInstaller


class _DummyInstaller(ReleaseInstaller):
    github_api_url = 'https://example.invalid/releases/latest'
    display_name = 'Dummy'

    def _asset_matches(self, name: str) -> bool:
        return name.endswith('.bin')

    def _install(self, downloaded_file: Path) -> None:
        pass


class _FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, headers: dict[str, str] | None = None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


class TestReleaseInstallerDownload(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.installer = _DummyInstaller(Path(self._tmp.name))

    @patch('servers.release_installer.urllib.request.urlopen')
    def test_download_uses_timeout_user_agent_and_reports_progress(self, mock_urlopen):
        payload = b'x' * 100
        mock_urlopen.return_value = _FakeResponse(payload, headers={'Content-Length': '100'})
        progress_values = []
        self.installer.progress.connect(progress_values.append)

        asset = {
            'name': 'tool.bin',
            'browser_download_url': 'https://example.invalid/tool.bin',
            'size': 0,
        }
        downloaded = self.installer._download(asset)
        self.addCleanup(lambda: downloaded.unlink(missing_ok=True))

        self.assertEqual(downloaded.read_bytes(), payload)
        req, kwargs = mock_urlopen.call_args[0][0], mock_urlopen.call_args[1]
        self.assertEqual(req.get_header('User-agent'), _USER_AGENT)
        self.assertEqual(kwargs.get('timeout'), 30)
        self.assertIn(99, progress_values)

    @patch('servers.release_installer.urllib.request.urlopen')
    def test_download_cleans_up_temp_file_on_error(self, mock_urlopen):
        resp = MagicMock()
        resp.__enter__.return_value = resp
        resp.headers = {}
        resp.read.side_effect = TimeoutError('timed out')
        mock_urlopen.return_value = resp

        created_paths = []
        real_ntf = tempfile.NamedTemporaryFile

        def tracking_ntf(*args, **kwargs):
            f = real_ntf(*args, **kwargs)
            created_paths.append(Path(f.name))
            return f

        asset = {
            'name': 'tool.bin',
            'browser_download_url': 'https://example.invalid/tool.bin',
            'size': 100,
        }
        with (
            patch('servers.release_installer.tempfile.NamedTemporaryFile', side_effect=tracking_ntf),
            self.assertRaises(TimeoutError),
        ):
            self.installer._download(asset)

        self.assertEqual(len(created_paths), 1)
        self.assertFalse(created_paths[0].exists())
