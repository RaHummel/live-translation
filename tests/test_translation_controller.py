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
            self.config.output_settings, self.config.translator_settings.aws_settings.target_languages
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
