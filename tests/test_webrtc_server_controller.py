import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from constants import MEDIAMTX_ICE_UDP_PORT, MEDIAMTX_RTSP_PORT, MEDIAMTX_WEBRTC_PORT
from controllers.webrtc_server_controller import WebRTCServerController, build_mediamtx_config


class TestBuildMediaMTXConfig(unittest.TestCase):
    def test_only_required_protocols_enabled_and_bound_locally(self):
        config = build_mediamtx_config(Path('/tmp/mediamtx.log'), ['192.168.1.10'])
        self.assertIn(f'rtspAddress: 127.0.0.1:{MEDIAMTX_RTSP_PORT}', config)
        self.assertIn(f'webrtcAddress: 127.0.0.1:{MEDIAMTX_WEBRTC_PORT}', config)
        self.assertIn(f'webrtcLocalUDPAddress: :{MEDIAMTX_ICE_UDP_PORT}', config)
        self.assertIn("webrtcAdditionalHosts: ['192.168.1.10']", config)
        for disabled in ('rtmp: no', 'hls: no', 'srt: no', 'api: no'):
            self.assertIn(disabled, config)
        self.assertIn('all_others:', config)

    def test_windows_path_is_quoted(self):
        config = build_mediamtx_config(Path("C:\\Users\\O'Brien\\mediamtx.log"), [])
        self.assertIn("logFile: 'C:\\Users\\O''Brien\\mediamtx.log'", config)
        self.assertIn('webrtcAdditionalHosts: []', config)


class TestWebRTCServerController(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.install_dir = Path(self._tmp.name)
        self.controller = WebRTCServerController(self.install_dir)
        self.errors: list[str] = []
        self.controller.server_error.connect(self.errors.append)

    def tearDown(self):
        self.controller.stop()
        self._tmp.cleanup()

    def test_not_installed_emits_error(self):
        self.assertFalse(self.controller.is_installed())
        self.controller.start(0)
        self.assertEqual(len(self.errors), 1)
        self.assertIn('not found', self.errors[0])
        self.assertFalse(self.controller.is_running())

    @patch('controllers.webrtc_server_controller.port_open', return_value=True)
    @patch('controllers.webrtc_server_controller.find_mediamtx_binary')
    def test_port_in_use_emits_error(self, mock_find, _port_open):
        mock_find.return_value = self.install_dir / 'mediamtx'
        self.controller.start(0)
        self.assertEqual(len(self.errors), 1)
        self.assertIn('already in use', self.errors[0])

    def test_write_config_creates_file(self):
        path = WebRTCServerController.write_config(self.install_dir, ['10.0.0.2'])
        self.assertTrue(path.exists())
        self.assertIn('10.0.0.2', path.read_text(encoding='utf-8'))

    @patch(
        'controllers.webrtc_server_controller.display_name',
        side_effect=lambda code: {'de-DE': 'German', 'en-US': 'English'}[code],
    )
    def test_set_channels_sorted_by_name(self, _display_name):
        self.controller.set_channels({'en-US', 'de-DE'})
        self.assertEqual(self.controller._channels, [('en-US', 'English'), ('de-DE', 'German')])

    def test_web_url_none_when_not_running(self):
        self.assertIsNone(self.controller.web_url())

    def _fake_running_web_server(self, port: int) -> None:
        web_server = MagicMock()
        web_server.is_running.return_value = True
        web_server.port = port
        self.controller._web_server = web_server

    def test_web_url_uses_hostname_and_omits_port_80(self):
        self.controller._hostname = 'translation.lan'
        self._fake_running_web_server(80)
        self.assertEqual(self.controller.web_url(), 'http://translation.lan/')

    def test_web_url_falls_back_to_ip(self):
        self.controller._host_ip = '192.168.1.50'
        self._fake_running_web_server(8080)
        self.assertEqual(self.controller.web_url(), 'http://192.168.1.50:8080/')

    def test_stop_when_not_running_is_noop(self):
        stopped = MagicMock()
        self.controller.server_stopped.connect(stopped)
        self.controller.stop()
        stopped.assert_not_called()

    def test_stop_terminates_process_and_web_server(self):
        process = MagicMock()
        process.poll.return_value = None
        web_server = MagicMock()
        self.controller._process = process
        self.controller._web_server = web_server
        stopped = MagicMock()
        self.controller.server_stopped.connect(stopped)

        self.controller.stop()

        process.terminate.assert_called_once()
        web_server.stop.assert_called_once()
        stopped.assert_called_once()
        self.assertFalse(self.controller.is_running())


if __name__ == '__main__':
    unittest.main()
