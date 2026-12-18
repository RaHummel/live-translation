import unittest
from unittest.mock import MagicMock, patch

from config.model.config_models import (
    AWSSettings,
    InputSettings,
    MumbleSettings,
    OutputSettings,
    SpeakerSettings,
    TranslatorSettings,
    UserConfig,
)
from controllers.translation_controller import TranslationController
from core.factory import create_outputs

from .stubs import SoundInputStub, SoundOutputStub, TranslatorStub


class TestTranslationController(unittest.TestCase):
    def setUp(self):
        self.controller = TranslationController()
        for name in ('resolve_input_config', 'resolve_output_config'):
            resolver = patch(f'core.factory.{name}', side_effect=lambda config, _: config)
            resolver.start()
            self.addCleanup(resolver.stop)

        # Mock signals to verify emissions
        self.controller.status_message_signal = MagicMock()
        self.controller.status_label_signal = MagicMock()
        self.controller.start_button_enabled = MagicMock()
        self.controller.stop_button_enabled = MagicMock()

        # Dummy config
        self.config = UserConfig(
            input_settings=InputSettings('mic', 0, 16000, 1),
            output_settings=OutputSettings(
                'speaker', 16000, 1024, SpeakerSettings('spk', 0), MumbleSettings('localhost', 64738, {})
            ),
            translator_settings=TranslatorSettings(
                translator='aws',
                aws_settings=AWSSettings('us-central-1', 'en-US', True, {'de-DE': MagicMock()}),
            ),
        )

    @patch('core.factory.AWSTranslator')
    @patch('core.factory.create_speaker_outputs')
    @patch('controllers.translation_controller.Microphone')
    @patch('controllers.translation_controller.TranslationRunner')
    @patch('controllers.translation_controller.threading.Thread')
    def test_start_service_success_speaker(self, mock_thread, mock_translation, mock_mic, mock_outputs, mock_aws):
        # Arrange
        translator_stub = TranslatorStub()
        speaker_stub = SoundOutputStub()
        microphone_stub = SoundInputStub()
        mock_translation_inst = MagicMock()

        mock_aws.return_value = translator_stub
        mock_outputs.return_value = {'de-DE': speaker_stub}
        mock_mic.return_value = microphone_stub
        mock_translation.return_value = mock_translation_inst

        # Act
        self.controller.start_service(self.config)

        # Assert
        mock_aws.assert_called_once()
        mock_outputs.assert_called_once_with(
            self.config.output_settings, list(self.config.translator_settings.aws_settings.target_languages)
        )
        mock_mic.assert_called_once()
        mock_translation.assert_called_once_with(
            translator_stub, microphone_stub, {'de-DE': speaker_stub}, None, self.controller.service_error.emit
        )

        # Verify thread started
        mock_thread.assert_called_once_with(
            target=self.controller._run_service, daemon=True, name='TranslationServiceThread'
        )
        self.assertTrue(mock_thread.return_value.start.called)
        self.controller.status_label_signal.emit.assert_any_call('Status: Running')

    def test_start_service_unsupported_translator(self):
        self.config.translator_settings.translator = 'unsupported'

        self.controller.start_service(self.config)

        self.controller.status_label_signal.emit.assert_any_call('Status: Error')
        self.controller.status_message_signal.emit.assert_called()

    def test_only_first_playback_error_per_run_opens_a_dialog(self):
        on_error = MagicMock()
        self.controller.service_error.connect(on_error)
        self.controller._callbacks.report_error('TTS failed 1')
        self.controller._callbacks.report_error('TTS failed 2')
        on_error.assert_called_once()
        self.assertIn('TTS failed 1', on_error.call_args.args[0])
        self.controller.status_message_signal.emit.assert_any_call('TTS failed 1', 10000)
        self.controller.status_message_signal.emit.assert_any_call('TTS failed 2', 10000)

    @patch('controllers.translation_controller.threading.Thread')
    @patch('controllers.translation_controller.TranslationRunner')
    @patch('controllers.translation_controller.Microphone')
    def test_playback_error_dialog_is_shown_again_after_restart(self, _mic, _runner, _thread):
        on_error = MagicMock()
        self.controller.service_error.connect(on_error)
        self.controller._report_playback_error('first run')
        self.controller._active = False
        with (
            patch('controllers.translation_controller.create_translator', return_value=(TranslatorStub(), {})),
            patch('controllers.translation_controller.create_outputs', return_value={}),
        ):
            self.controller.start_service(self.config)
        self.controller._report_playback_error('second run')
        self.assertEqual(on_error.call_count, 2)

    @patch('controllers.translation_controller.threading.Thread')
    @patch('controllers.translation_controller.Microphone')
    def test_cancel_during_startup_cleans_up_and_never_starts_thread(self, _mic, mock_thread):
        output = MagicMock()
        stopped = MagicMock()
        self.controller.service_stopped = MagicMock()
        self.controller.service_stopped.emit = stopped

        def create_outputs_and_cancel(*_args):
            self.controller.stop_service()
            return {'en-US': output}

        with (
            patch('controllers.translation_controller.create_translator', return_value=(TranslatorStub(), {})),
            patch('controllers.translation_controller.create_outputs', side_effect=create_outputs_and_cancel),
            patch('controllers.translation_controller.create_source_output') as source,
        ):
            self.controller.start_service(self.config)

        source.assert_not_called()
        output.stop_audio_stream.assert_called_once()
        mock_thread.return_value.start.assert_not_called()
        stopped.assert_called_once()
        self.assertFalse(self.controller.is_active())
        self.controller.status_label_signal.emit.assert_called_with('Status: Stopped')
        self.controller.start_button_enabled.emit.assert_called_with(True)

    @patch('controllers.translation_controller.threading.Thread')
    def test_cancel_requested_before_startup_begins_aborts_it(self, mock_thread):
        self.controller.cancel_startup()
        with patch('core.factory.validate_audio_config') as validate:
            self.controller.start_service(self.config)
        validate.assert_not_called()
        mock_thread.return_value.start.assert_not_called()
        self.assertFalse(self.controller.is_active())
        self.assertFalse(self.controller._cancel_requested)

    @patch('controllers.translation_controller.threading.Thread')
    def test_stop_service_starts_shutdown_thread(self, mock_thread):
        self.controller.stop_service()

        mock_thread.assert_called_once()
        self.assertTrue(mock_thread.return_value.start.called)
        self.controller.status_label_signal.emit.assert_any_call('Status: Stopping...')

    def test_shutdown_and_join_logic(self):
        mock_translation_inst = MagicMock()
        mock_thread = MagicMock()
        mock_thread.is_alive.side_effect = [True, False]

        self.controller._translation = mock_translation_inst
        self.controller._translation_thread = mock_thread

        self.controller._shutdown_and_join()

        mock_translation_inst.stop.assert_called_once()
        mock_thread.join.assert_called_once_with(timeout=10)
        self.controller.status_label_signal.emit.assert_any_call('Status: Stopped')

    @patch('core.factory.WebRTCOutput')
    def test_create_outputs_webrtc_connects_each_language(self, mock_output_cls):
        self.config.output_settings.output_method = 'webrtc'
        outputs = create_outputs(self.config, {'de-DE': None, 'en-US': None})

        self.assertEqual(set(outputs), {'de-DE', 'en-US'})
        self.assertEqual(mock_output_cls.return_value.connect.call_count, 2)

    @patch('core.factory.WebRTCOutput')
    def test_create_outputs_webrtc_passes_playback_callback(self, mock_output_cls):
        callback = MagicMock()
        self.config.output_settings.output_method = 'webrtc'
        create_outputs(self.config, {'de-DE': None}, callback)

        mock_output_cls.assert_called_once_with(self.config.output_settings, 'de-DE', on_playback=callback)

    @patch('core.factory.WebRTCOutput')
    def test_create_outputs_webrtc_cleans_up_on_failure(self, mock_output_cls):
        first, second = MagicMock(), MagicMock()
        second.connect.side_effect = ConnectionError('down')
        mock_output_cls.side_effect = [first, second]
        self.config.output_settings.output_method = 'webrtc'

        with self.assertRaises(ConnectionError):
            create_outputs(self.config, {'de-DE': None, 'en-US': None})
        first.stop_audio_stream.assert_called_once()

    def test_create_outputs_webrtc_requires_languages(self):
        self.config.output_settings.output_method = 'webrtc'
        with self.assertRaises(ValueError):
            create_outputs(self.config, {})

    def test_create_outputs_unsupported_method(self):
        self.config.output_settings.output_method = 'carrier-pigeon'
        with self.assertRaises(ValueError):
            create_outputs(self.config, {'de-DE': None})

    def test_target_text_is_published_to_hub(self):
        hub = MagicMock()
        self.controller._transcript_hub = hub
        self.controller.update_target_field_signal = MagicMock()

        self.controller._on_target_text('de-DE', 'Hallo')

        self.controller.update_target_field_signal.emit.assert_called_once_with('de-DE', 'Hallo')
        hub.publish.assert_called_once_with('de-DE', 'Hallo', None)

    def test_stop_timeout_does_not_report_success_or_unlock_settings(self):
        self.controller._active = True
        self.controller._translation = MagicMock()
        self.controller._translation_thread = MagicMock()
        self.controller._translation_thread.is_alive.return_value = True
        self.controller.service_error = MagicMock()
        self.controller.service_stopped = MagicMock()
        self.controller._shutdown_and_join()
        self.assertTrue(self.controller.is_active())
        self.controller.service_error.emit.assert_called_once()
        self.controller.service_stopped.emit.assert_not_called()
