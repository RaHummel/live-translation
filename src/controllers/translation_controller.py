import logging
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal

from config.model.config_models import UserConfig
from core.factory import create_outputs, create_source_output, create_translator, resolve_audio_config
from core.interfaces import LiveSoundOutput, SoundOutput
from core.translation_callbacks import TranslationCallbacks
from core.translation_runner import TranslationRunner
from inputs.microphone import Microphone
from servers.webrtc.transcript_hub import TranscriptHub

LOGGER = logging.getLogger(__name__)


class _StartupCancelled(Exception):
    """Raised between startup steps after the user requested a stop."""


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
            report_error=self._report_playback_error,
        )
        self._translation_thread: Optional[threading.Thread] = None
        self._translation: Optional[TranslationRunner] = None
        self._transcript_hub: Optional[TranscriptHub] = None
        self._active = False
        self._stopping = False
        self._finished = False
        self._starting = False
        self._cancel_requested = False
        self._playback_error_reported = False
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
                self._cancel_requested = False
                raise RuntimeError('Audio service is already running or stopping.')
            self._transcript_hub = transcript_hub
            self._active = True
            self._stopping = False
            self._finished = False
            self._starting = True
            self._playback_error_reported = False
        self.status_message_signal.emit('Translation service starting...', 3000)
        self.start_button_enabled.emit(False)
        self.stop_button_enabled.emit(True)
        self.status_label_signal.emit('Status: Starting...')
        LOGGER.debug('Initiating translation service setup.')

        lang_to_output: dict[str, SoundOutput] = {}
        source_output: LiveSoundOutput | None = None
        try:
            self._raise_if_cancelled()
            provider = config.translator_settings.provider_settings()
            target_languages = provider.target_languages if provider is not None else {}
            automatic_input = config.input_settings.input_sample_rate is None
            automatic_output = config.output_settings.output_sample_rate is None
            config, original_only = resolve_audio_config(config, target_languages)
            self._raise_if_cancelled()
            microphone = Microphone(config.input_settings)
            if original_only:
                translator = None
            else:
                translator, target_languages = create_translator(config, self._callbacks)
                self._raise_if_cancelled()
                on_playback = transcript_hub.set_playing if transcript_hub is not None else None
                lang_to_output = create_outputs(config, target_languages, on_playback)
                self._raise_if_cancelled()
            source_output = create_source_output(config)
            LOGGER.debug('Microphone input initialized.')

            self._translation = TranslationRunner(
                translator, microphone, lang_to_output, source_output, self.service_error.emit
            )
            self._translation_thread = threading.Thread(
                target=self._run_service, daemon=True, name='TranslationServiceThread'
            )
            rate_status = (
                f'Input: {config.input_settings.input_sample_rate} Hz '
                f'({"Automatic" if automatic_input else "Manual"}) — {config.input_settings.input_device}'
            )
            if not original_only:
                rate_status += (
                    f'; TTS Output: {config.output_settings.require_sample_rate()} Hz '
                    f'({"Automatic" if automatic_output else "Manual"})'
                )
            self.status_label_signal.emit('Status: Original audio' if original_only else 'Status: Running')
            self.status_message_signal.emit(rate_status, 10000)
            with self._state_lock:
                if self._cancel_requested:
                    raise _StartupCancelled()
                self._starting = False
                # Started under the lock so a concurrent stop_service() always sees a running thread.
                self._translation_thread.start()
            LOGGER.info('Translation service thread started.')

        except _StartupCancelled:
            self._abort_startup(lang_to_output, source_output)
            LOGGER.info('Translation service startup cancelled.')
            self.status_label_signal.emit('Status: Stopped')
            self.status_message_signal.emit('Translation service start cancelled.', 3000)
            self._reset_gui_state_on_error()
            self.service_stopped.emit()
        except Exception as e:
            self._abort_startup(lang_to_output, source_output)
            error_msg = f'Failed to start translation service: {e}'
            self.status_message_signal.emit(error_msg, 7000)
            self.status_label_signal.emit('Status: Error')
            LOGGER.critical(error_msg, exc_info=True)
            self.service_error.emit(error_msg)
            self._reset_gui_state_on_error()

    def _raise_if_cancelled(self) -> None:
        with self._state_lock:
            if self._cancel_requested:
                raise _StartupCancelled()

    def _abort_startup(self, lang_to_output: dict[str, SoundOutput], source_output: LiveSoundOutput | None) -> None:
        with self._state_lock:
            self._active = False
            self._starting = False
            self._cancel_requested = False
            self._transcript_hub = None
        for output in lang_to_output.values():
            output.stop_audio_stream()
        if source_output is not None:
            source_output.stop_audio_stream()

    def _report_playback_error(self, message: str) -> None:
        """Show every playback error in the status bar, but only the first one per run as a dialog."""
        self.status_message_signal.emit(message, 10000)
        with self._state_lock:
            first = not self._playback_error_reported
            self._playback_error_reported = True
        if first:
            self.service_error.emit(f'{message}\n\nFurther playback errors are only shown in the status bar.')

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
        """Initiates a non-blocking shutdown, or cancels a startup that is still in progress."""
        with self._state_lock:
            starting = self._starting
            if not starting:
                if self._stopping:
                    return
                self._stopping = True
        if starting:
            self.cancel_startup()
            return
        self.status_message_signal.emit('Translation service stopping...', 5000)
        self.start_button_enabled.emit(False)
        self.stop_button_enabled.emit(False)
        self.status_label_signal.emit('Status: Stopping...')
        LOGGER.debug('Initiating translation service shutdown.')

        shutdown_thread = threading.Thread(target=self._shutdown_and_join, daemon=True)
        shutdown_thread.start()

    def cancel_startup(self) -> None:
        """Abort a pending or running start_service() at its next step.

        May be called before start_service() begins (e.g. while its worker thread starts up). Blocking device or
        server calls still have to return before the startup is aborted.
        """
        with self._state_lock:
            self._cancel_requested = True
        self.status_message_signal.emit('Cancelling translation service start...', 5000)
        self.stop_button_enabled.emit(False)
        self.status_label_signal.emit('Status: Stopping...')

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


class ServiceStartupWorker(QObject):
    """Keep device probes and pipeline initialization off the GUI thread."""

    finished = Signal()

    def __init__(self, controller: TranslationController, config: UserConfig, hub: TranscriptHub | None):
        super().__init__()
        self.controller = controller
        self.config = config
        self.hub = hub

    def run(self) -> None:
        try:
            self.controller.start_service(self.config, self.hub)
        finally:
            self.finished.emit()
