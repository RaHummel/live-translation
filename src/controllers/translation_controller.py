import logging
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal

from config.model.config_models import UserConfig
from core.factory import create_outputs, create_source_output, create_translator, validate_audio_config
from core.interfaces import LiveSoundOutput, SoundOutput
from core.translation_callbacks import TranslationCallbacks
from core.translation_runner import TranslationRunner
from inputs.microphone import Microphone
from servers.webrtc.transcript_hub import TranscriptHub

LOGGER = logging.getLogger(__name__)


class TranslationController(QObject):
    """
    Controller responsible for orchestrating the translation service.
    Handles component initialization, thread management, and lifecycle events.
    """

    # Signals to communicate with the UI
    status_message_signal = Signal(str, int)
    status_label_signal = Signal(str)
    start_button_enabled = Signal(bool)
    stop_button_enabled = Signal(bool)
    update_source_field_signal = Signal(str)
    update_target_field_signal = Signal(str, str)
    service_stopped = Signal()
    service_error = Signal(str)

    def __init__(self):
        super().__init__()
        self._callbacks = TranslationCallbacks(
            update_source_field=self.update_source_field_signal.emit,
            update_target_field=self._on_target_text,
        )
        self._translation_thread: Optional[threading.Thread] = None
        self._translation: Optional[TranslationRunner] = None
        self._transcript_hub: Optional[TranscriptHub] = None
        self._active = False
        self._stopping = False
        self._finished = False
        self._state_lock = threading.Lock()

    def is_active(self) -> bool:
        with self._state_lock:
            return self._active

    def start_service(self, config: UserConfig, transcript_hub: Optional[TranscriptHub] = None):
        """Initializes and starts the translation service in a separate thread.

        Args:
            config: The current user configuration.
            transcript_hub: Optional hub that additionally receives the translated text
                (used by the WebRTC output to show the translation in the web UI).
        """
        with self._state_lock:
            if self._active:
                raise RuntimeError('Audio service is already running or stopping.')
            self._transcript_hub = transcript_hub
            self._active = True
            self._stopping = False
            self._finished = False
        self.status_message_signal.emit('Translation service starting...', 3000)
        self.start_button_enabled.emit(False)
        self.stop_button_enabled.emit(True)
        self.status_label_signal.emit('Status: Starting...')
        LOGGER.debug('Initiating translation service setup.')

        lang_to_output: dict[str, SoundOutput] = {}
        source_output: LiveSoundOutput | None = None
        try:
            provider = config.translator_settings.provider_settings()
            target_languages = provider.target_languages if provider is not None else {}
            original_only = validate_audio_config(config, target_languages)
            microphone = Microphone(config.input_settings)
            if original_only:
                translator = None
            else:
                translator, target_languages = create_translator(config, self._callbacks)
                on_playback = transcript_hub.set_playing if transcript_hub is not None else None
                lang_to_output = create_outputs(config, target_languages, on_playback)
            source_output = create_source_output(config)
            LOGGER.debug('Microphone input initialized.')

            self._translation = TranslationRunner(
                translator, microphone, lang_to_output, source_output, self.service_error.emit
            )
            self._translation_thread = threading.Thread(
                target=self._run_service, daemon=True, name='TranslationServiceThread'
            )
            self.status_label_signal.emit('Status: Original audio' if original_only else 'Status: Running')
            self.status_message_signal.emit('Translation service is now running!', 3000)
            self._translation_thread.start()
            LOGGER.info('Translation service thread started.')

        except Exception as e:
            with self._state_lock:
                self._active = False
                self._transcript_hub = None
            for output in lang_to_output.values():
                output.stop_audio_stream()
            if source_output is not None:
                source_output.stop_audio_stream()
            error_msg = f'Failed to start translation service: {e}'
            self.status_message_signal.emit(error_msg, 7000)
            self.status_label_signal.emit('Status: Error')
            LOGGER.critical(error_msg, exc_info=True)
            self.service_error.emit(error_msg)
            self._reset_gui_state_on_error()

    def _run_service(self) -> None:
        try:
            assert self._translation is not None
            self._translation.run()
        finally:
            with self._state_lock:
                should_finish = not self._stopping and self._active
            if should_finish:
                self._finish_service()

    def stop_service(self):
        """Initiates a non-blocking shutdown of the translation service."""
        with self._state_lock:
            if self._stopping:
                return
            self._stopping = True
        self.status_message_signal.emit('Translation service stopping...', 5000)
        self.start_button_enabled.emit(False)
        self.stop_button_enabled.emit(False)
        self.status_label_signal.emit('Status: Stopping...')
        LOGGER.debug('Initiating translation service shutdown.')

        shutdown_thread = threading.Thread(target=self._shutdown_and_join, daemon=True)
        shutdown_thread.start()

    def _on_target_text(self, language: str, text: str, segment_id: Optional[int] = None) -> None:
        """Forwards translated text to the GUI and, if set, to the web UI transcript hub."""
        self.update_target_field_signal.emit(language, text)
        with self._state_lock:
            hub = self._transcript_hub
        if hub is not None:
            try:
                hub.publish(language, text, segment_id)
            except Exception as e:
                LOGGER.error('Failed to publish transcript for %s: %s', language, e)

    def _shutdown_and_join(self):
        """Runs in a separate thread to cleanly stop the translation service."""
        if self._translation and self._translation_thread and self._translation_thread.is_alive():
            try:
                self._translation.stop()
                LOGGER.debug('Signaled translation service to stop. Waiting for thread to join...')
                self._translation_thread.join(timeout=10)
                if self._translation_thread.is_alive():
                    LOGGER.error('Audio service did not stop within the timeout.')
                    self.service_error.emit('Audio service did not stop. Settings remain locked until it exits.')
                    with self._state_lock:
                        self._stopping = False
                    return
            except Exception as e:
                LOGGER.error(f'Error during thread shutdown: {e}', exc_info=True)
                self.service_error.emit(f'Failed to stop audio service: {e}')
                with self._state_lock:
                    self._stopping = False
                return

        self._finish_service()

    def _finish_service(self) -> None:
        with self._state_lock:
            if self._finished:
                return
            self._finished = True
            self._active = False
            self._stopping = False
            self._transcript_hub = None
        LOGGER.info('Translation service stopped')
        self.status_label_signal.emit('Status: Stopped')
        self.status_message_signal.emit('Translation service stopped.', 3000)
        self.start_button_enabled.emit(True)
        self.stop_button_enabled.emit(False)
        self.service_stopped.emit()

    def _reset_gui_state_on_error(self):
        """Resets the GUI state after a startup failure."""
        self.start_button_enabled.emit(True)
        self.stop_button_enabled.emit(False)
