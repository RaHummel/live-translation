"""Shared output selection, independent of cloud credentials and physical hardware."""

import json
import unittest
from dataclasses import asdict, replace
from unittest.mock import MagicMock, patch

import sounddevice
from pymumble_py3.constants import PYMUMBLE_SAMPLERATE

from config.config_manager import ConfigManager
from constants import OUTPUT_RATE_CANDIDATES
from core.factory import create_source_output, resolve_output_config, validate_audio_config
from outputs.mumble import MumbleClient
from outputs.speaker import SpeakerRouter, create_speaker_outputs
from outputs.webrtc import WebRTCOutput


def config_for(provider='google', method='webrtc', rate=None):
    return ConfigManager.create_user_config(
        {
            'input_settings': {'input_sample_rate': 48000},
            'output_settings': {
                'output_method': method,
                'output_sample_rate': rate,
                'speaker_settings': {
                    'output_device_index': 3,
                    'language_channel_mapping': {'en-US': 1, 'fr-FR': 4},
                },
            },
            'translator_settings': {
                'translator': provider,
                f'{provider}_settings': {'source_language': 'de-DE'},
            },
        }
    )


class TestOutputRateConfig(unittest.TestCase):
    def test_defaults_null_and_legacy_manual_round_trip(self):
        self.assertIsNone(ConfigManager.create_user_config({}).output_settings.output_sample_rate)
        for rate in (None, 8000, 16000, 24000, 44100, 96000):
            with self.subTest(rate=rate):
                config = config_for(rate=rate)
                restored = ConfigManager.create_user_config(json.loads(json.dumps(asdict(config))))
                self.assertEqual(restored.output_settings.output_sample_rate, rate)

    def test_invalid_types_and_values_fall_back_to_automatic(self):
        for rate in (True, False, '16000', 'auto', 16000.0, 0, -1, 7999, 192001):
            with self.subTest(rate=rate), self.assertLogs('config.config_manager', level='WARNING'):
                self.assertIsNone(config_for(rate=rate).output_settings.output_sample_rate)

    def test_network_auto_strategy_does_not_probe_devices_or_cloud(self):
        for provider, method, expected in (
            ('google', 'webrtc', 24000),
            ('aws', 'webrtc', 16000),
            ('google', 'mumble', PYMUMBLE_SAMPLERATE),
            ('aws', 'mumble', PYMUMBLE_SAMPLERATE),
        ):
            with (
                self.subTest(provider=provider, method=method),
                patch('core.factory.get_audio_device') as device,
                patch('core.factory.GoogleTranslator') as google,
                patch('core.factory.AWSTranslator') as aws,
            ):
                config = config_for(provider, method)
                config.output_settings.mumble_settings.use_custom_server = True
                before = asdict(config)
                runtime = resolve_output_config(config, ['en-US', 'fr-FR'])
                self.assertEqual(runtime.output_settings.output_sample_rate, expected)
                self.assertEqual(asdict(config), before)
                self.assertIs(runtime.input_settings, config.input_settings)
                device.assert_not_called()
                google.assert_not_called()
                aws.assert_not_called()

    def test_manual_network_rates_preserved(self):
        for provider, method, rates in (
            ('google', 'webrtc', (8000, 12000, 16000, 24000, 48000)),
            ('aws', 'webrtc', (8000, 16000)),
            ('google', 'mumble', (PYMUMBLE_SAMPLERATE,)),
        ):
            for rate in rates:
                with self.subTest(provider=provider, method=method, rate=rate):
                    self.assertEqual(
                        resolve_output_config(
                            config_for(provider, method, rate), ['en-US']
                        ).output_settings.output_sample_rate,
                        rate,
                    )

    def test_manual_conflicts_fail_early_without_probe(self):
        for provider, method, rate, message in (
            ('google', 'webrtc', 44100, 'WebRTC'),
            ('aws', 'webrtc', 24000, 'AWS Polly'),
            ('aws', 'speaker', 48000, 'AWS Polly'),
            ('google', 'mumble', 8000, 'Mumble'),
            ('aws', 'mumble', 8000, 'Mumble'),
        ):
            with self.subTest(provider=provider, method=method), patch('core.factory.get_audio_device') as device:
                config = config_for(provider, method, rate)
                config.output_settings.mumble_settings.use_custom_server = True
                with self.assertRaisesRegex(ValueError, message):
                    validate_audio_config(config, ['en-US'])
                device.assert_not_called()

    def test_original_only_skips_tts_even_with_unused_manual_conflict(self):
        config = config_for('aws', 'webrtc', 44100)
        self.assertTrue(validate_audio_config(config, []))
        with patch('core.factory.get_audio_device') as device:
            self.assertIs(resolve_output_config(config, []), config)
            device.assert_not_called()
        with patch('core.factory.WebRTCOutput') as output:
            create_source_output(config)
            self.assertEqual(output.call_args.args[0].output_sample_rate, 48000)
        self.assertEqual(config.output_settings.output_sample_rate, 44100)

    def test_original_rate_does_not_replace_resolved_tts_rate(self):
        runtime = resolve_output_config(config_for(), ['en-US'])
        with patch('core.factory.WebRTCOutput') as output:
            create_source_output(runtime)
            self.assertEqual(output.call_args.args[0].output_sample_rate, 48000)
        self.assertEqual(runtime.output_settings.output_sample_rate, 24000)

    def test_unresolved_auto_cannot_reach_outputs(self):
        settings = config_for().output_settings
        for constructor in (
            lambda: WebRTCOutput(settings, 'en-US'),
            lambda: MumbleClient(settings, 'en-US'),
            lambda: SpeakerRouter(settings, {'en-US': 1}),
        ):
            with self.assertRaisesRegex(ValueError, 'Automatic output sample rate must be resolved'):
                constructor()

    def test_webrtc_24000_frames_keep_fixed_48000_rtp_clock(self):
        with patch('outputs.webrtc.opuslib.Encoder') as encoder:
            output = WebRTCOutput(
                replace(config_for().output_settings, output_sample_rate=24000), 'en-US', publisher=MagicMock()
            )
        self.assertEqual(output._frame_samples, 480)
        self.assertEqual(output._frame_bytes, 960)
        self.assertEqual(output._timestamp_step, 960)
        self.assertEqual(encoder.call_args.args[:2], (24000, 1))
        output.stop_audio_stream()


class TestSpeakerRateResolution(unittest.TestCase):
    def setUp(self):
        patcher = patch('utils.audio_devices.sounddevice')
        self.sd = patcher.start()
        self.addCleanup(patcher.stop)
        self.sd.default.device = (0, 7)
        self.device = {
            'name': 'Interface',
            'max_output_channels': 8,
            'hostapi': 2,
            'default_samplerate': 48000.0,
        }
        self.sd.query_devices.return_value = self.device
        self.sd.query_hostapis.return_value = {'name': 'WASAPI'}
        self.config = config_for(method='speaker')

    def resolve(self, languages=('en-US', 'fr-FR')):
        return resolve_output_config(self.config, languages)

    def checked_rates(self):
        return [call.kwargs['samplerate'] for call in self.sd.check_output_settings.call_args_list]

    def test_device_default_and_actual_routing_are_shared_and_pinned(self):
        before = asdict(self.config)
        runtime = self.resolve()
        self.assertEqual(asdict(self.config), before)
        self.assertEqual(runtime.output_settings.output_sample_rate, 48000)
        self.assertEqual(runtime.output_settings.speaker_settings.output_device_index, 3)
        self.sd.check_output_settings.assert_called_once_with(
            device=3, channels=4, dtype='int16', samplerate=48000, extra_settings=None
        )
        with patch('outputs.speaker.sounddevice.RawOutputStream'):
            outputs = create_speaker_outputs(runtime.output_settings, ['en-US', 'fr-FR'])
        self.assertIs(outputs['en-US']._router, outputs['fr-FR']._router)
        self.assertEqual(outputs['en-US']._router._sample_rate, 48000)
        self.assertEqual(self.sd.query_devices.call_args.args, (3, 'output'))
        outputs['en-US'].stop_audio_stream()

    def test_default_rejected_falls_back_deduplicated(self):
        self.sd.check_output_settings.side_effect = [sounddevice.PortAudioError('unsupported'), None]
        self.assertEqual(self.resolve().output_settings.output_sample_rate, 24000)
        self.assertEqual(self.checked_rates(), [48000, 24000])

    def test_aws_filters_default_and_candidates_before_hardware_probe(self):
        self.config.translator_settings.translator = 'aws'
        self.sd.check_output_settings.side_effect = [sounddevice.PortAudioError('unsupported'), None]
        self.assertEqual(self.resolve().output_settings.output_sample_rate, 8000)
        self.assertEqual(self.checked_rates(), [16000, 8000])

    def test_aws_supported_default_is_preferred(self):
        self.config.translator_settings.translator = 'aws'
        self.device['default_samplerate'] = 8000
        self.assertEqual(self.resolve().output_settings.output_sample_rate, 8000)
        self.assertEqual(self.checked_rates(), [8000])

    def test_google_invalid_default_is_filtered(self):
        self.device['default_samplerate'] = 4000
        self.assertEqual(self.resolve().output_settings.output_sample_rate, 24000)
        self.assertEqual(self.checked_rates(), [24000])

    def test_all_candidates_fail_with_device_api_routing_and_rates(self):
        self.sd.check_output_settings.side_effect = sounddevice.PortAudioError('unsupported')
        with self.assertRaisesRegex(ValueError, r'Interface .*WASAPI.*routing.*4 channel.*48000.*24000'):
            self.resolve()
        self.assertEqual(set(self.checked_rates()), set(OUTPUT_RATE_CANDIDATES))
        self.assertEqual(len(self.checked_rates()), len(set(self.checked_rates())))

    def test_manual_failure_is_not_replaced(self):
        self.config.output_settings.output_sample_rate = 44100
        self.sd.check_output_settings.side_effect = sounddevice.PortAudioError('unsupported')
        with self.assertRaisesRegex(ValueError, 'Manual rates are not automatically replaced'):
            self.resolve()
        self.assertEqual(self.checked_rates(), [44100])

    def test_manual_success_is_not_replaced_by_device_default(self):
        self.config.output_settings.output_sample_rate = 22050
        self.assertEqual(self.resolve().output_settings.output_sample_rate, 22050)
        self.assertEqual(self.checked_rates(), [22050])

    def test_single_unmapped_language_uses_channel_one(self):
        self.config.output_settings.speaker_settings.language_channel_mapping = {}
        self.resolve(['es-ES'])
        self.assertEqual(self.sd.check_output_settings.call_args.kwargs['channels'], 1)

    def test_mapping_errors_precede_device_queries(self):
        for mapping, message in (
            ({'en-US': 1}, 'Missing speaker'),
            ({'en-US': 1, 'fr-FR': 1}, 'different output channel'),
            ({'en-US': True, 'fr-FR': 4}, 'positive integers'),
        ):
            with self.subTest(mapping=mapping):
                self.config.output_settings.speaker_settings.language_channel_mapping = mapping
                with self.assertRaisesRegex(ValueError, message):
                    self.resolve()
                self.sd.query_devices.assert_not_called()

    def test_channel_limit_precedes_format_probe(self):
        self.device['max_output_channels'] = 2
        with self.assertRaisesRegex(ValueError, 'supports 2 channels'):
            self.resolve()
        self.sd.check_output_settings.assert_not_called()

    def test_initial_missing_device_falls_back_once_and_removed_pinned_device_fails(self):
        self.sd.query_devices.side_effect = [ValueError('missing'), self.device]
        with self.assertLogs('utils.audio_devices', level='WARNING'):
            runtime = self.resolve()
        self.assertEqual(runtime.output_settings.speaker_settings.output_device_index, 7)
        self.sd.query_devices.reset_mock(side_effect=True)
        self.sd.query_devices.side_effect = ValueError('removed')
        with self.assertRaisesRegex(ValueError, 'no longer available'):
            create_speaker_outputs(runtime.output_settings, ['en-US', 'fr-FR'])
        self.sd.query_devices.assert_called_once_with(7, 'output')

    def test_api_entry_is_not_silently_switched(self):
        for index, api, rate in ((3, 'WASAPI', 48000), (7, 'MME', 44100), (9, 'DirectSound', 22050)):
            self.config.output_settings.speaker_settings.output_device_index = index
            self.sd.query_hostapis.return_value = {'name': api}
            self.device['default_samplerate'] = rate
            with self.assertLogs('core.factory', level='INFO') as logs:
                runtime = self.resolve()
            self.assertEqual(runtime.output_settings.speaker_settings.output_device_index, index)
            self.assertEqual(runtime.output_settings.output_sample_rate, rate)
            self.assertIn(api, logs.output[-1])
