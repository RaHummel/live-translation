import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QComboBox

from config.model.config_models import SpeakerSettings
from gui.speaker_widget import SpeakerWidget


class TestSpeakerWidget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @patch(
        'gui.speaker_widget.Speaker.list_output_devices',
        return_value=[{'name': 'Interface', 'index': 7, 'max_output_channels': 4}],
    )
    def test_assigns_and_returns_distinct_default_channels(self, _mock_devices):
        widget = SpeakerWidget(SpeakerSettings('Interface', 7))
        self.addCleanup(widget.deleteLater)

        widget.set_target_languages({'de-DE', 'en-US'})
        mapping = widget.get_channel_mapping()

        self.assertEqual(set(mapping), {'de-DE', 'en-US'})
        self.assertEqual(set(mapping.values()), {1, 2})
        self.assertEqual(widget.channel_mapping_table.rowCount(), 2)

    @patch(
        'gui.speaker_widget.Speaker.list_output_devices',
        return_value=[{'name': 'Interface', 'index': 7, 'max_output_channels': 4}],
    )
    def test_preserves_loaded_channel_mapping(self, _mock_devices):
        widget = SpeakerWidget(SpeakerSettings('Interface', 7, {'de-DE': 3}))
        self.addCleanup(widget.deleteLater)

        widget.set_target_languages({'de-DE'})

        channel_combo = widget.channel_mapping_table.cellWidget(0, 1)
        self.assertIsInstance(channel_combo, QComboBox)
        self.assertEqual(channel_combo.currentData(), 3)

    def test_switching_api_mode_keeps_physical_device(self):
        preferred = [{'name': 'Interface', 'index': 7, 'max_output_channels': 4, 'host_api_name': 'Windows WASAPI'}]
        every = [
            {'name': 'Interface', 'index': 2, 'max_output_channels': 2, 'host_api_name': 'MME'},
            *preferred,
        ]
        with patch(
            'gui.speaker_widget.Speaker.list_output_devices',
            side_effect=lambda all_apis: every if all_apis else preferred,
        ):
            widget = SpeakerWidget(SpeakerSettings('Interface', 7))
            self.addCleanup(widget.deleteLater)
            widget.set_target_languages({'de-DE'})

            widget.set_show_all_apis(True)
            self.assertEqual(widget.output_device.count(), 2)
            self.assertEqual(widget.output_device.currentText(), 'Interface (Windows WASAPI)')

            widget.output_device.setCurrentIndex(0)
            with patch('gui.device_combo.preferred_device_index', return_value=7):
                widget.set_show_all_apis(False)

        self.assertEqual((widget.output_device.count(), widget.output_device.currentData()), (1, 7))
        channel_combo = widget.channel_mapping_table.cellWidget(0, 1)
        self.assertEqual(channel_combo.count(), 4)
