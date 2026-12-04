import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from controllers.output_server_coordinator import OutputServerCoordinator


class TestMumblePortForwarding(unittest.TestCase):
    def setUp(self):
        mumble_settings = SimpleNamespace(superuser_password='secret', port=64800)
        self.config_manager = SimpleNamespace(
            config=SimpleNamespace(output_settings=SimpleNamespace(mumble_settings=mumble_settings))
        )
        self.mumble = MagicMock()
        self.mumble.is_running.return_value = False
        self.webrtc = MagicMock()
        self.coordinator = OutputServerCoordinator(self.config_manager, self.mumble, self.webrtc)

    def test_manual_start_uses_configured_port(self):
        self.coordinator.start_mumble_server()

        self.mumble.start.assert_called_once_with('secret', first_init=False, port=64800)

    def test_translation_start_uses_configured_port(self):
        config = SimpleNamespace(
            output_settings=SimpleNamespace(mumble_settings=SimpleNamespace(port=64800)),
            translator_settings=SimpleNamespace(provider_settings=MagicMock(return_value=None)),
        )

        self.coordinator._start_with_mumble(config, {'de'}, MagicMock())

        self.mumble.start.assert_called_once_with('secret', first_init=False, port=64800)
