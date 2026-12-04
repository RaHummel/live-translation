import unittest
from unittest.mock import patch

from utils.audio_devices import get_audio_device, list_audio_device_variants, list_audio_devices


class TestAudioDevices(unittest.TestCase):
    @patch('utils.audio_devices.sounddevice')
    def test_get_configured_device(self, mock_sounddevice):
        mock_sounddevice.query_devices.return_value = {'name': 'Output', 'max_output_channels': 4}

        device = get_audio_device(3, 'output')

        mock_sounddevice.query_devices.assert_called_once_with(3, 'output')
        self.assertEqual(device['index'], 3)

    @patch('utils.audio_devices.sounddevice')
    def test_invalid_configured_device_falls_back_to_default(self, mock_sounddevice):
        mock_sounddevice.PortAudioError = RuntimeError
        mock_sounddevice.default.device = (1, 2)
        mock_sounddevice.query_devices.side_effect = [
            ValueError('missing'),
            {'name': 'Default', 'max_output_channels': 2},
        ]

        device = get_audio_device(99, 'output')

        self.assertEqual(device['index'], 2)
        self.assertEqual(device['name'], 'Default')

    @patch('utils.audio_devices.sounddevice')
    def test_list_devices_filters_direction_and_includes_host_api(self, mock_sounddevice):
        mock_sounddevice.query_devices.return_value = [
            {
                'name': 'Input only',
                'max_output_channels': 0,
                'hostapi': 0,
                'default_samplerate': 48000,
                'default_low_output_latency': 0.01,
            },
            {
                'name': 'Speaker',
                'max_output_channels': 2,
                'hostapi': 0,
                'default_samplerate': 48000,
                'default_low_output_latency': 0.01,
            },
        ]
        mock_sounddevice.query_hostapis.return_value = [{'name': 'Core Audio'}]

        devices = list_audio_devices('output')

        self.assertEqual(
            devices,
            [
                {
                    'name': 'Speaker',
                    'index': 1,
                    'max_output_channels': 2,
                    'host_api_name': 'Core Audio',
                }
            ],
        )

    @patch('utils.audio_devices.sys.platform', 'win32')
    @patch('utils.audio_devices.sounddevice')
    def test_windows_lists_duplicate_device_once_using_lowest_latency_endpoint(self, mock_sounddevice):
        mock_sounddevice.query_devices.return_value = [
            {
                'name': 'G06-BT',
                'max_input_channels': 1,
                'hostapi': 0,
                'default_samplerate': 16000,
                'default_low_input_latency': 0.04,
            },
            {
                'name': 'G06-BT',
                'max_input_channels': 1,
                'hostapi': 1,
                'default_samplerate': 48000,
                'default_low_input_latency': 0.01,
            },
            {
                'name': 'Other Mic',
                'max_input_channels': 1,
                'hostapi': 0,
                'default_samplerate': 48000,
                'default_low_input_latency': 0.02,
            },
        ]
        mock_sounddevice.query_hostapis.return_value = [{'name': 'MME'}, {'name': 'WASAPI'}]

        devices = list_audio_devices('input')

        self.assertEqual([device['name'] for device in devices], ['G06-BT', 'Other Mic'])
        self.assertEqual(devices[0]['index'], 1)
        self.assertEqual(devices[0]['host_api_name'], 'WASAPI')
        self.assertEqual(len(list_audio_device_variants('input')), 3)

    @patch('utils.audio_devices.sys.platform', 'win32')
    @patch('utils.audio_devices.sounddevice')
    def test_windows_manual_mode_returns_all_host_api_variants(self, mock_sounddevice):
        mock_sounddevice.query_devices.return_value = [
            {'name': 'G06-BT', 'max_input_channels': 1, 'hostapi': 0},
            {'name': 'G06-BT', 'max_input_channels': 1, 'hostapi': 1},
        ]
        mock_sounddevice.query_hostapis.return_value = [{'name': 'MME'}, {'name': 'Windows WASAPI'}]

        devices = list_audio_devices('input', group_host_apis=False)

        self.assertEqual([device['index'] for device in devices], [0, 1])
        self.assertEqual([device['host_api_name'] for device in devices], ['MME', 'Windows WASAPI'])
