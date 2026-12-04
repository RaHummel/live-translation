"""Coordinates the embedded output servers (Mumble / WebRTC) with the start of the translation."""

import logging
import secrets
from collections.abc import Callable
from typing import Optional

from PySide6.QtCore import QObject, Signal, SignalInstance

from config.config_manager import ConfigManager
from config.model.config_models import UserConfig, WebRTCSettings
from constants import OutputMethod
from core.factory import source_audio_enabled, validate_audio_config
from servers.mumble.server_controller import MumbleServerController
from servers.webrtc.server_controller import WebRTCServerController
from servers.webrtc.transcript_hub import TranscriptHub
from utils.audio_sample_rates import resolve_automatic_sample_rates
from utils.language_names import display_name, source_audio_name

LOGGER = logging.getLogger(__name__)

#: Callback that actually starts the translation (config, optional transcript hub for the web UI).
StartTranslation = Callable[[UserConfig, Optional[TranscriptHub]], None]


def connect_once(
    success_signal: SignalInstance,
    error_signal: SignalInstance,
    on_success: Callable[[], None],
    on_error: Callable[[str], None],
) -> Callable[[], None]:
    """Connects one-shot handlers: whichever signal fires first disconnects both handlers again."""

    connected = True

    def _disconnect() -> None:
        nonlocal connected
        if not connected:
            return
        connected = False
        success_signal.disconnect(_on_success)
        error_signal.disconnect(_on_error)

    def _on_success() -> None:
        _disconnect()
        on_success()

    def _on_error(msg: str) -> None:
        _disconnect()
        on_error(msg)

    success_signal.connect(_on_success)
    error_signal.connect(_on_error)
    return _disconnect


class OutputServerCoordinator(QObject):
    """Makes sure the embedded output server is ready before the translation starts.

    - Mumble (embedded server): start server → create language channels → start translation.
    - WebRTC: start MediaMTX + web UI → start translation (with the web UI transcript hub).
    - Speaker / custom Mumble server: start translation directly.

    Signals:
        error (str, str): Title and message of a failure the user should be informed about.
        warning (str, str): Title and message of a precondition that is not met.
    """

    error = Signal(str, str)
    warning = Signal(str, str)

    def __init__(
        self,
        config_manager: ConfigManager,
        mumble_controller: MumbleServerController,
        webrtc_controller: WebRTCServerController,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._config_manager = config_manager
        self._mumble = mumble_controller
        self._webrtc = webrtc_controller
        self._pending_connections: list[Callable[[], None]] = []

    def _connect_once(
        self,
        success: SignalInstance,
        error: SignalInstance,
        on_success: Callable[[], None],
        on_error: Callable[[str], None],
    ) -> None:
        self._pending_connections.append(connect_once(success, error, on_success, on_error))

    def cancel_start(self) -> None:
        for disconnect in self._pending_connections:
            disconnect()
        self._pending_connections.clear()

    def start_translation(
        self, config: UserConfig, target_languages: set[str], start_translation: StartTranslation
    ) -> None:
        """Prepares the output server required by *config* and then calls *start_translation*."""
        config = resolve_automatic_sample_rates(config)
        output = config.output_settings
        validate_audio_config(config, target_languages)
        if (
            output.output_method == OutputMethod.MUMBLE
            and not output.mumble_settings.use_custom_server
            and not self._mumble.is_installed()
        ):
            self.warning.emit(
                'Mumble Server Missing',
                'The Mumble server is not installed yet. Please install it in the Audio tab first.',
            )
            return
        if (
            output.output_method == OutputMethod.MUMBLE
            and not output.mumble_settings.use_custom_server
            and self._mumble.is_installed()
        ):
            self._start_with_mumble(config, target_languages, start_translation)
        elif output.output_method == OutputMethod.WEBRTC:
            self._start_with_webrtc(config, target_languages, start_translation)
        else:
            start_translation(config, None)

    def start_mumble_server(self) -> None:
        """Starts the embedded Mumble server (e.g. from the manual start button)."""
        password, first_init = self._superuser_password()
        port = self._config_manager.config.output_settings.mumble_settings.port
        self._mumble.start(password, first_init=first_init, port=port)

    def start_webrtc_server(
        self, settings: WebRTCSettings, target_languages: set[str], source_language: str | None = None
    ) -> None:
        """Starts MediaMTX + web UI (e.g. from the manual start button)."""
        self._webrtc.set_channels(target_languages, source_language)
        self._webrtc.start(settings.web_port, settings.host_ip, settings.hostname)

    def stop_servers(self) -> None:
        self.cancel_start()
        self._mumble.stop()
        self._webrtc.stop()

    # ------------------------------------------------------------------
    # Mumble
    # ------------------------------------------------------------------

    def _start_with_mumble(
        self, config: UserConfig, target_languages: set[str], start_translation: StartTranslation
    ) -> None:
        password, first_init = self._superuser_password()
        config.output_settings.mumble_settings.superuser_password = password

        def sync_channels_then_start() -> None:
            def on_synced() -> None:
                # Embedded server channels are named after the language display name (see
                # MumbleChannelManager) — the MumbleClient resolves its channel via this mapping.
                config.output_settings.mumble_settings.language_channel_mapping = {
                    lang: display_name(lang) for lang in target_languages
                }
                start_translation(config, None)

            self._connect_once(
                self._mumble.channels_synced,
                self._mumble.channels_sync_error,
                on_synced,
                lambda msg: self.error.emit('Mumble Channel Error', f'Could not create Mumble channels:\n{msg}'),
            )
            LOGGER.debug('Syncing Mumble channels: %s', target_languages)
            provider = config.translator_settings.provider_settings()
            source_channel = (
                source_audio_name(provider.source_language)
                if source_audio_enabled(config) and provider is not None
                else None
            )
            self._mumble.sync_channels(target_languages, source_channel)

        if self._mumble.is_running():
            sync_channels_then_start()
            return

        self._connect_once(
            self._mumble.server_started,
            self._mumble.server_error,
            sync_channels_then_start,
            lambda msg: self.error.emit('Mumble Server Error', f'Could not start Mumble server:\n{msg}'),
        )
        self._mumble.start(
            password,
            first_init=first_init,
            port=config.output_settings.mumble_settings.port,
        )

    def _superuser_password(self) -> tuple[str, bool]:
        """Returns (password, first_init); generates and persists a password on first use."""
        mumble_settings = self._config_manager.config.output_settings.mumble_settings
        if mumble_settings.superuser_password is not None:
            return mumble_settings.superuser_password, False

        mumble_settings.superuser_password = secrets.token_urlsafe(16)
        self._config_manager.store_config(self._config_manager.config)
        LOGGER.info('Generated new superuser password and saved config.')
        return mumble_settings.superuser_password, True

    # ------------------------------------------------------------------
    # WebRTC
    # ------------------------------------------------------------------

    def _start_with_webrtc(
        self, config: UserConfig, target_languages: set[str], start_translation: StartTranslation
    ) -> None:
        if not self._webrtc.is_installed():
            self.warning.emit(
                'WebRTC Server Missing',
                'The WebRTC server is not installed yet. Please install it in the Audio tab first.',
            )
            return

        def start() -> None:
            start_translation(config, self._webrtc.transcript_hub)

        if self._webrtc.is_running():
            provider = config.translator_settings.provider_settings()
            source_language = (
                provider.source_language if source_audio_enabled(config) and provider is not None else None
            )
            self._webrtc.set_channels(target_languages, source_language)
            start()
            return

        # The error itself is reported by the generic server_error handler of the main window.
        self._connect_once(self._webrtc.server_started, self._webrtc.server_error, start, lambda _msg: None)
        provider = config.translator_settings.provider_settings()
        source_language = provider.source_language if source_audio_enabled(config) and provider is not None else None
        self.start_webrtc_server(config.output_settings.webrtc_settings, target_languages, source_language)
