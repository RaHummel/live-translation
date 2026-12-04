import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from config.model.config_models import InputSettings, MumbleSettings, OutputSettings, SpeakerSettings
from gui.audio_widget import AudioWidget
from inputs.microphone import Microphone


class TestAudioWidgetInputDevices(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_device_list_tracks_automatic_mode_and_preserves_selection(self):
        endpoints = [
            {'name': 'G06-BT', 'index': 0, 'max_input_channels': 1, 'host_api_name': 'MME'},
            {'name': 'G06-BT', 'index': 1, 'max_input_channels': 1, 'host_api_name': 'Windows WASAPI'},
        ]
        grouped = [endpoints[1]]

        def list_devices(group_host_apis=True):
            return grouped if group_host_apis else endpoints

        input_settings = InputSettings('G06-BT', 1, 16000, 1)
        output_settings = OutputSettings(
            'speaker',
            16000,
            1024,
            SpeakerSettings(None, None),
            MumbleSettings('localhost', 64738, {}),
        )
        with (
            patch('gui.audio_widget.sys.platform', 'win32'),
            patch.object(Microphone, 'list_input_devices', side_effect=list_devices),
        ):
            widget = AudioWidget(input_settings, output_settings, automatic_sample_rates=True)
            self.addCleanup(widget.deleteLater)

            self.assertEqual(widget.input_device.count(), 1)
            self.assertEqual(widget.input_device.currentData(), 1)

            widget.set_automatic_sample_rates(False)

            self.assertEqual(widget.input_device.count(), 2)
            self.assertEqual(widget.input_device.itemText(0), 'G06-BT (MME)')
            self.assertEqual(widget.input_device.itemText(1), 'G06-BT (Windows WASAPI)')
            self.assertEqual(widget.input_device.currentData(), 1)

            widget.input_device.setCurrentIndex(0)
            widget.set_automatic_sample_rates(True)

            self.assertEqual(widget.input_device.count(), 1)
            self.assertEqual(widget.input_device.currentData(), 1)
