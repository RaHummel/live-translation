import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QComboBox

from gui.device_combo import populate_device_combo
from utils.audio_devices import (
    check_input_device,
    list_audio_devices,
    preferred_device_index,
    wasapi_settings,
)

HOST_APIS = [
    {'name': 'MME'},
    {'name': 'Windows DirectSound'},
    {'name': 'Windows WASAPI'},
    {'name': 'Windows WDM-KS'},
]
LONG_NAME = 'Mikrofon (Realtek(R) High Definition Audio)'


def _device(name, hostapi, inputs=2):
    return {'name': name, 'hostapi': hostapi, 'max_input_channels': inputs, 'max_output_channels': 0}


RAW_DEVICES = [
    _device('Microsoft Sound Mapper - Input', 0),
    _device(LONG_NAME[:31], 0),  # MME truncates names
    _device('USB Mic', 0),
    _device('Primary Sound Capture Driver', 1),
    _device(LONG_NAME, 1),
    _device('USB Mic', 1),
    _device(LONG_NAME, 2),
    _device('Line In (Only MME)', 0),
    _device('Speakers', 2, inputs=0),
]


class TestDeviceApiFilter(unittest.TestCase):
    def setUp(self):
        sd_patcher = patch('utils.audio_devices.sounddevice')
        self.sd = sd_patcher.start()
        self.addCleanup(sd_patcher.stop)
        self.sd.query_devices.return_value = RAW_DEVICES
        self.sd.query_hostapis.side_effect = lambda index=None: HOST_APIS if index is None else HOST_APIS[index]
        platform_patcher = patch('utils.audio_devices.sys.platform', 'win32')
        platform_patcher.start()
        self.addCleanup(platform_patcher.stop)

    def _entries(self, **kwargs):
        return [(d['index'], d['host_api_name']) for d in list_audio_devices('input', **kwargs)]

    def test_keeps_one_entry_per_device_preferring_wasapi(self):
        self.assertEqual(
            self._entries(all_apis=False),
            [(5, 'Windows DirectSound'), (6, 'Windows WASAPI'), (7, 'MME')],
        )

    def test_all_apis_lists_every_entry(self):
        self.assertEqual(len(self._entries(all_apis=True)), 8)

    def test_other_platforms_are_not_filtered(self):
        with patch('utils.audio_devices.sys.platform', 'darwin'):
            self.assertEqual(len(self._entries(all_apis=False)), 8)
            self.assertEqual(preferred_device_index(1, 'input'), 1)

    def test_short_prefix_names_are_not_merged(self):
        self.sd.query_devices.return_value = [_device('Mic', 0), _device('Mic Array', 2)]
        self.assertEqual(self._entries(all_apis=False), [(0, 'MME'), (1, 'Windows WASAPI')])

    def test_hidden_entry_maps_to_preferred_entry(self):
        self.assertEqual(preferred_device_index(1, 'input'), 6)
        self.assertEqual(preferred_device_index(2, 'input'), 5)
        self.assertIsNone(preferred_device_index(99, 'input'))

    def test_wasapi_auto_convert_only_for_differing_rate(self):
        wasapi = {'host_api_name': 'Windows WASAPI', 'default_samplerate': 48000.0}
        mme = {'host_api_name': 'MME', 'default_samplerate': 48000.0}

        self.assertIsNone(wasapi_settings(wasapi, 48000))
        self.assertIsNone(wasapi_settings(mme, 16000))
        self.assertIs(wasapi_settings(wasapi, 16000), self.sd.WasapiSettings.return_value)
        self.sd.WasapiSettings.assert_called_once_with(auto_convert=True)

    def test_probe_passes_wasapi_settings(self):
        device = {'index': 6, 'hostapi': 2, 'max_input_channels': 2, 'default_samplerate': 48000.0}

        check_input_device(device, 1, 16000)

        self.sd.check_input_settings.assert_called_once_with(
            device=6,
            channels=1,
            dtype='int16',
            samplerate=16000,
            extra_settings=self.sd.WasapiSettings.return_value,
        )


class TestPopulateDeviceCombo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_shows_api_suffix_and_maps_hidden_selection(self):
        combo = QComboBox()
        devices = [{'name': 'USB Mic', 'index': 5, 'host_api_name': 'Windows DirectSound'}]
        listener = MagicMock()
        combo.currentIndexChanged.connect(listener)

        with patch('gui.device_combo.preferred_device_index', return_value=5) as preferred:
            populate_device_combo(combo, devices, 'input', 2, 'USB Mic (MME)', show_api=False)

        preferred.assert_called_once_with(2, 'input')
        self.assertEqual((combo.currentText(), combo.currentData()), ('USB Mic', 5))
        listener.assert_not_called()

        populate_device_combo(combo, devices, 'input', 5, None, show_api=True)
        self.assertEqual(combo.currentText(), 'USB Mic (Windows DirectSound)')


if __name__ == '__main__':
    unittest.main()
