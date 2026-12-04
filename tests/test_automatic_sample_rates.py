import unittest
from unittest.mock import patch

import sounddevice

from config.model.config_models import (
    InputSettings,
    MumbleSettings,
    OutputSettings,
    SpeakerSettings,
    TranslatorSettings,
    UserConfig,
)
from utils.audio_sample_rates import resolve_automatic_sample_rates


def make_config(
    *,
    automatic: bool = True,
    output_method: str = 'speaker',
    include_source_audio: bool = False,
    provider: str = 'aws',
) -> UserConfig:
    return UserConfig(
        input_settings=InputSettings('mic', 2, 16000, 1),
        output_settings=OutputSettings(
            output_method=output_method,
            output_sample_rate=8000,
            chunk_len=1024,
            speaker_settings=SpeakerSettings(None, None),
            mumble_settings=MumbleSettings('localhost', 64738, {}),
            include_source_audio=include_source_audio,
        ),
        translator_settings=TranslatorSettings(provider),
        automatic_sample_rates=automatic,
    )


class TestAutomaticSampleRates(unittest.TestCase):
    def setUp(self):
        self.device_patcher = patch(
            'utils.audio_sample_rates.get_audio_device',
            return_value={
                'index': 2,
                'name': 'Test Microphone',
                'max_input_channels': 2,
                'default_samplerate': 16000.0,
            },
        )
        self.variants_patcher = patch(
            'utils.audio_sample_rates.list_audio_device_variants',
            return_value=[
                {
                    'index': 2,
                    'name': 'Test Microphone',
                    'max_input_channels': 2,
                    'default_samplerate': 48000.0,
                    'default_low_latency': 0.01,
                    'host_api_name': 'WASAPI',
                }
            ],
        )
        self.check_patcher = patch('utils.audio_sample_rates.sounddevice.check_input_settings')
        self.get_device = self.device_patcher.start()
        self.get_variants = self.variants_patcher.start()
        self.check_settings = self.check_patcher.start()
        self.addCleanup(self.device_patcher.stop)
        self.addCleanup(self.variants_patcher.stop)
        self.addCleanup(self.check_patcher.stop)

    def test_auto_uses_supported_device_default_and_common_tts_rate(self):
        config = make_config()

        resolved = resolve_automatic_sample_rates(config)

        self.assertEqual(resolved.input_settings.input_sample_rate, 48000)
        self.assertEqual(resolved.output_settings.output_sample_rate, 16000)
        self.assertEqual(config.input_settings.input_sample_rate, 16000)
        self.check_settings.assert_called_once_with(device=2, channels=1, dtype='int16', samplerate=48000)

    def test_automatic_selection_uses_lowest_latency_compatible_host_api(self):
        self.get_variants.return_value = [
            {
                'index': 2,
                'name': 'Test Microphone',
                'max_input_channels': 2,
                'default_samplerate': 48000.0,
                'default_low_latency': 0.02,
                'host_api_name': 'MME',
            },
            {
                'index': 3,
                'name': 'Test Microphone',
                'max_input_channels': 2,
                'default_samplerate': 44100.0,
                'default_low_latency': 0.005,
                'host_api_name': 'WASAPI',
            },
        ]

        resolved = resolve_automatic_sample_rates(make_config())

        self.assertEqual(resolved.input_settings.input_device_index, 3)
        self.assertEqual(resolved.input_settings.input_sample_rate, 44100)
        self.check_settings.assert_called_once_with(device=3, channels=1, dtype='int16', samplerate=44100)

    def test_automatic_selection_falls_back_to_next_host_api_if_fastest_fails(self):
        self.get_variants.return_value = [
            {
                'index': 3,
                'name': 'Test Microphone',
                'max_input_channels': 2,
                'default_samplerate': 44100.0,
                'default_low_latency': 0.005,
                'host_api_name': 'WASAPI',
            },
            {
                'index': 2,
                'name': 'Test Microphone',
                'max_input_channels': 2,
                'default_samplerate': 48000.0,
                'default_low_latency': 0.02,
                'host_api_name': 'MME',
            },
        ]

        def check_device_settings(**kwargs):
            if kwargs['device'] == 3:
                raise sounddevice.PortAudioError('unsupported')

        self.check_settings.side_effect = check_device_settings

        resolved = resolve_automatic_sample_rates(make_config())

        self.assertEqual(resolved.input_settings.input_device_index, 2)
        self.assertEqual(resolved.input_settings.input_sample_rate, 48000)
        self.assertEqual(self.check_settings.call_count, 7)
        self.assertTrue(all(call.kwargs['device'] == 3 for call in self.check_settings.call_args_list[:6]))
        self.assertEqual(self.check_settings.call_args_list[-1].kwargs['device'], 2)

    def test_auto_falls_back_when_device_default_is_rejected(self):
        self.check_settings.side_effect = [
            sounddevice.PortAudioError('Invalid sample rate'),
            None,
        ]

        resolved = resolve_automatic_sample_rates(make_config())

        self.assertEqual(resolved.input_settings.input_sample_rate, 16000)
        self.assertEqual(self.check_settings.call_count, 2)

    def test_auto_uses_only_rates_supported_by_stt_provider(self):
        self.get_variants.return_value[0]['default_samplerate'] = 22050.0
        config = make_config(provider='google')

        resolved = resolve_automatic_sample_rates(config)

        self.assertEqual(resolved.input_settings.input_sample_rate, 16000)
        self.check_settings.assert_called_once_with(device=2, channels=1, dtype='int16', samplerate=16000)

    def test_manual_mode_keeps_configured_rates_without_device_probe(self):
        config = make_config(automatic=False)

        resolved = resolve_automatic_sample_rates(config)

        self.assertIs(resolved, config)
        self.get_device.assert_not_called()
        self.check_settings.assert_not_called()

    def test_auto_reports_when_no_candidate_rate_is_supported(self):
        self.check_settings.side_effect = sounddevice.PortAudioError('Invalid sample rate')

        with self.assertRaisesRegex(ValueError, 'No compatible input sample rate'):
            resolve_automatic_sample_rates(make_config())

    def test_auto_reports_channel_mismatch_before_rate_probing(self):
        config = make_config()
        config.input_settings.input_channels = 3

        with self.assertRaisesRegex(ValueError, 'supports 2 channels'):
            resolve_automatic_sample_rates(config)

        self.check_settings.assert_not_called()
