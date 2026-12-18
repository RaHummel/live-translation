import unittest
from dataclasses import asdict
from unittest.mock import MagicMock, patch

import sounddevice

from config.config_manager import ConfigManager
from core.factory import resolve_input_config, validate_audio_config
from utils.audio_devices import get_audio_device, list_audio_devices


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
            {'name': 'Input only', 'max_output_channels': 0, 'hostapi': 0},
            {'name': 'Speaker', 'max_output_channels': 2, 'hostapi': 0},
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

    @patch('utils.audio_devices.sounddevice')
    def test_pinned_missing_device_does_not_fall_back(self, mock_sounddevice):
        mock_sounddevice.query_devices.side_effect = ValueError('removed')
        with self.assertRaisesRegex(ValueError, 'no longer available'):
            get_audio_device(3, 'input', allow_fallback=False)
        mock_sounddevice.query_devices.assert_called_once_with(3, 'input')


class TestInputRateResolution(unittest.TestCase):
    def setUp(self):
        self.patcher = patch('utils.audio_devices.sounddevice')
        self.sd = self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.sd.default.device = (0, 1)
        self.device = {
            'name': 'Microphone',
            'hostapi': 2,
            'max_input_channels': 2,
            'default_samplerate': 48000.0,
        }
        self.sd.query_devices.return_value = self.device
        self.sd.query_hostapis.return_value = {'name': 'WASAPI'}
        self.config = ConfigManager.create_user_config(
            {'input_settings': {'input_device_index': 3}, 'output_settings': {'output_method': 'speaker'}}
        )

    def resolve(self, languages=('en-US',)):
        return resolve_input_config(self.config, languages)

    def test_prefers_device_default_and_preserves_auto_and_output(self):
        before = asdict(self.config)
        with self.assertLogs('core.factory', level='INFO') as logs:
            runtime = self.resolve()
        self.assertEqual(runtime.input_settings.input_sample_rate, 48000)
        self.assertIsNone(runtime.output_settings.output_sample_rate)
        self.assertEqual(runtime.input_settings.input_device_index, 3)
        self.assertEqual(asdict(self.config), before)
        self.assertIsNot(runtime.input_settings, self.config.input_settings)
        self.assertIs(runtime.output_settings, self.config.output_settings)
        self.sd.query_devices.assert_called_once_with(3, 'input')
        self.sd.check_input_settings.assert_called_once_with(
            device=3, channels=1, dtype='int16', samplerate=48000, extra_settings=None
        )
        self.assertIn('WASAPI', logs.output[-1])
        self.assertIn('Automatic', logs.output[-1])

    def test_rejected_default_falls_back_and_deduplicates(self):
        self.sd.check_input_settings.side_effect = [sounddevice.PortAudioError('unsupported'), None]
        self.assertEqual(self.resolve().input_settings.input_sample_rate, 16000)
        self.assertEqual([c.kwargs['samplerate'] for c in self.sd.check_input_settings.call_args_list], [48000, 16000])

    def test_default_outside_stt_limits_is_not_probed(self):
        self.device['default_samplerate'] = 96000
        self.assertEqual(self.resolve().input_settings.input_sample_rate, 16000)
        self.sd.check_input_settings.assert_called_once_with(
            device=3, channels=1, dtype='int16', samplerate=16000, extra_settings=None
        )

    def test_manual_rate_is_checked_exactly_and_never_replaced(self):
        self.config.input_settings.input_sample_rate = 44100
        self.assertEqual(self.resolve().input_settings.input_sample_rate, 44100)
        self.sd.check_input_settings.assert_called_once_with(
            device=3, channels=1, dtype='int16', samplerate=44100, extra_settings=None
        )
        self.sd.check_input_settings.reset_mock()
        self.sd.check_input_settings.side_effect = sounddevice.PortAudioError('unsupported')
        with self.assertRaisesRegex(ValueError, 'Manual rates are not automatically replaced'):
            self.resolve()
        self.assertEqual(self.sd.check_input_settings.call_count, 1)

    def test_manual_outside_stt_limits_fails_without_probe(self):
        self.config.input_settings.input_sample_rate = 96000
        with self.assertRaisesRegex(ValueError, '8000–48000'):
            self.resolve()
        self.sd.check_input_settings.assert_not_called()

    def test_no_common_candidate_explains_device_api_and_requirements(self):
        self.sd.check_input_settings.side_effect = sounddevice.PortAudioError('unsupported')
        with self.assertRaisesRegex(ValueError, r'Microphone .*WASAPI.*int16.*another device/API'):
            self.resolve()
        rates = [c.kwargs['samplerate'] for c in self.sd.check_input_settings.call_args_list]
        self.assertEqual(len(rates), len(set(rates)))

    def test_mono_is_used_and_device_limit_is_checked(self):
        self.resolve()
        self.assertEqual(self.sd.check_input_settings.call_args.kwargs['channels'], 1)
        self.sd.check_input_settings.reset_mock()
        self.sd.query_devices.return_value['max_input_channels'] = 0
        with self.assertRaises(ValueError):
            self.resolve()
        self.sd.check_input_settings.assert_not_called()

    def test_original_audio_filters_before_probing(self):
        for method, expected in (('mumble', 16000), ('webrtc', 48000)):
            self.sd.check_input_settings.reset_mock()
            self.config.output_settings.output_method = method
            self.assertTrue(validate_audio_config(self.config, []))
            self.assertEqual(self.resolve(()).input_settings.input_sample_rate, expected)
            self.sd.check_input_settings.assert_called_once_with(
                device=3, channels=1, dtype='int16', samplerate=expected, extra_settings=None
            )

    def test_original_with_translation_uses_common_rate(self):
        self.config.output_settings.output_method = 'mumble'
        self.assertFalse(validate_audio_config(self.config, ['en-US']))
        self.assertEqual(self.resolve().input_settings.input_sample_rate, 16000)
        self.sd.check_input_settings.assert_called_once_with(
            device=3, channels=1, dtype='int16', samplerate=16000, extra_settings=None
        )

    def test_webrtc_skips_non_opus_default(self):
        self.device['default_samplerate'] = 44100
        self.config.output_settings.output_method = 'webrtc'
        self.assertEqual(self.resolve().input_settings.input_sample_rate, 16000)
        self.sd.check_input_settings.assert_called_once_with(
            device=3, channels=1, dtype='int16', samplerate=16000, extra_settings=None
        )

    def test_same_name_different_api_entries_are_not_switched(self):
        for index, api, default_rate in ((3, 'WASAPI', 48000), (7, 'MME', 44100), (9, 'DirectSound', 22050)):
            self.config.input_settings.input_device_index = index
            self.device['default_samplerate'] = default_rate
            self.sd.query_hostapis.return_value = {'name': api}
            with self.assertLogs('core.factory', level='INFO') as logs:
                runtime = self.resolve()
            self.assertEqual(runtime.input_settings.input_device_index, index)
            self.assertEqual(runtime.input_settings.input_sample_rate, default_rate)
            self.assertIn(api, logs.output[-1])

    def test_missing_selected_device_fallback_is_logged_and_pinned(self):
        self.sd.query_devices.side_effect = [ValueError('missing'), self.device]
        with self.assertLogs('utils.audio_devices', level='WARNING'):
            runtime = self.resolve()
        self.assertEqual(runtime.input_settings.input_device_index, 0)
        self.sd.check_input_settings.assert_called_once_with(
            device=0, channels=1, dtype='int16', samplerate=48000, extra_settings=None
        )

    def test_cli_shares_one_runtime_config_with_all_components(self):
        from main import run_cli_mode

        self.config.translator_settings.aws_settings.target_languages = {'en-US': MagicMock()}
        self.config.output_settings.output_method = 'webrtc'
        with (
            patch('main.Microphone') as microphone,
            patch('main.create_translator', return_value=(MagicMock(), {})) as translator,
            patch('main.create_outputs', return_value={}) as outputs,
            patch('main.create_source_output', return_value=None) as source,
            patch('main.TranslationRunner') as runner,
        ):
            runner.return_value.error = None
            run_cli_mode(MagicMock(source_lang=None, target_lang=None), self.config)
        runtime = translator.call_args.args[0]
        self.assertEqual(runtime.input_settings.input_sample_rate, 48000)
        self.assertEqual(runtime.output_settings.output_sample_rate, 16000)
        self.assertIs(microphone.call_args.args[0], runtime.input_settings)
        self.assertIs(outputs.call_args.args[0], runtime)
        self.assertIs(source.call_args.args[0], runtime)
        self.assertIsNone(self.config.input_settings.input_sample_rate)
        self.assertIsNone(self.config.output_settings.output_sample_rate)
        self.assertEqual(self.sd.check_input_settings.call_count, 1)

    def test_gui_shares_one_runtime_config_and_reports_effective_rate(self):
        from controllers.translation_controller import TranslationController

        self.config.translator_settings.translator = 'google'
        self.config.output_settings.output_method = 'webrtc'
        self.config.translator_settings.google_settings.target_languages = {'en-US': MagicMock()}
        controller = TranslationController()
        controller.status_message_signal = MagicMock()
        with (
            patch('controllers.translation_controller.Microphone') as microphone,
            patch('controllers.translation_controller.create_translator', return_value=(MagicMock(), {})) as translator,
            patch('controllers.translation_controller.create_outputs', return_value={}) as outputs,
            patch('controllers.translation_controller.create_source_output', return_value=None) as source,
            patch('controllers.translation_controller.TranslationRunner'),
            patch('controllers.translation_controller.threading.Thread'),
        ):
            controller.start_service(self.config)
        runtime = translator.call_args.args[0]
        self.assertEqual(runtime.input_settings.input_sample_rate, 48000)
        self.assertIs(microphone.call_args.args[0], runtime.input_settings)
        self.assertIs(outputs.call_args.args[0], runtime)
        self.assertIs(source.call_args.args[0], runtime)
        self.assertIsNone(self.config.input_settings.input_sample_rate)
        self.assertEqual(self.sd.check_input_settings.call_count, 1)
        self.assertIn('48000 Hz (Automatic)', controller.status_message_signal.emit.call_args.args[0])
        self.assertIn('TTS Output: 24000 Hz (Automatic)', controller.status_message_signal.emit.call_args.args[0])
        self.assertIsNone(self.config.output_settings.output_sample_rate)

    def test_original_only_auto_cli_never_creates_cloud_clients(self):
        from main import run_cli_mode

        self.config.output_settings.output_method = 'mumble'
        with (
            patch('main.Microphone') as microphone,
            patch('main.create_translator') as translator,
            patch('main.create_outputs') as outputs,
            patch('main.create_source_output') as source,
            patch('main.TranslationRunner') as runner,
        ):
            runner.return_value.error = None
            run_cli_mode(MagicMock(source_lang=None, target_lang=None), self.config)
        translator.assert_not_called()
        outputs.assert_not_called()
        self.assertEqual(microphone.call_args.args[0].input_sample_rate, 16000)
        self.assertEqual(source.call_args.args[0].input_settings.input_sample_rate, 16000)
        self.assertIsNone(runner.call_args.args[0])
        self.assertIsNone(self.config.input_settings.input_sample_rate)

    def test_original_only_auto_gui_never_creates_cloud_clients(self):
        from controllers.translation_controller import TranslationController

        self.config.output_settings.output_method = 'webrtc'
        controller = TranslationController()
        with (
            patch('controllers.translation_controller.Microphone') as microphone,
            patch('controllers.translation_controller.create_translator') as translator,
            patch('controllers.translation_controller.create_outputs') as outputs,
            patch('controllers.translation_controller.create_source_output') as source,
            patch('controllers.translation_controller.TranslationRunner') as runner,
            patch('controllers.translation_controller.threading.Thread'),
        ):
            controller.start_service(self.config)
        translator.assert_not_called()
        outputs.assert_not_called()
        self.assertEqual(microphone.call_args.args[0].input_sample_rate, 48000)
        self.assertIs(source.call_args.args[0].input_settings, microphone.call_args.args[0])
        self.assertIsNone(runner.call_args.args[0])
        self.assertIsNone(self.config.input_settings.input_sample_rate)

    def test_microphone_device_removed_after_probe_is_not_replaced(self):
        from inputs.microphone import Microphone

        runtime = self.resolve()
        self.sd.query_devices.reset_mock()
        self.sd.query_devices.side_effect = ValueError('removed')
        with self.assertRaisesRegex(ValueError, 'no longer available'):
            Microphone(runtime.input_settings)
        self.sd.query_devices.assert_called_once_with(3, 'input')

    def test_structural_auto_validation_never_touches_hardware(self):
        for method in ('mumble', 'webrtc'):
            self.config.output_settings.output_method = method
            self.assertTrue(validate_audio_config(self.config, []))
        self.sd.query_devices.assert_not_called()
        self.sd.check_input_settings.assert_not_called()
