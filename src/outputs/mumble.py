import logging

from pymumble_py3 import Mumble
from pymumble_py3.constants import PYMUMBLE_CONN_STATE_CONNECTED, PYMUMBLE_SAMPLERATE

from config.model.config_models import OutputSettings
from constants import MUMBLE_TRANSLATOR_TOKEN, MUMBLE_TRANSLATOR_USERNAME_SUFFIX
from core.interfaces import AudioReadableStream, LiveSoundOutput

LOGGER = logging.getLogger(__name__)


class MumbleClient(LiveSoundOutput):
    username_postfix = MUMBLE_TRANSLATOR_USERNAME_SUFFIX

    def __init__(self, output_settings: OutputSettings, language: str):
        """Initializes the MumbleClient instance.

        Args:
            output_settings (OutputSettings): Output settings object.
            language (str): The language code.
        """

        self._output_settings = output_settings
        if output_settings.require_sample_rate() != PYMUMBLE_SAMPLERATE:
            raise ValueError(f'Mumble output requires {PYMUMBLE_SAMPLERATE} Hz PCM.')
        self._channel_name = self._output_settings.mumble_settings.language_channel_mapping[language]

        self._username = language + '_' + MumbleClient.username_postfix
        self._stopped = False

        self._mumble = Mumble(
            host=self._output_settings.mumble_settings.ip_address,
            port=self._output_settings.mumble_settings.port,
            user=self._username,
            password='',
            tokens=[MUMBLE_TRANSLATOR_TOKEN],
            reconnect=False,
        )

        LOGGER.debug('Mumble client initialized')

    def connect(self):
        """Connects to the Mumble server and moves to the target channel"""
        LOGGER.info('Connect to Mumble server')

        self._mumble.start()
        # Wait for the connection to be established
        self._mumble.is_ready()

        if self._mumble.connected != PYMUMBLE_CONN_STATE_CONNECTED:
            LOGGER.error('Failed to connect to Mumble server')
            self.stop_audio_stream()
            raise ConnectionError(
                f'Could not connect to Mumble server at {self._output_settings.mumble_settings.ip_address}:'
                f'{self._output_settings.mumble_settings.port}. Please check your configuration and ensure '
                'the server is reachable.'
            )

        LOGGER.debug('Mumble client connected and ready')
        self._move_to_channel()

    def stop_audio_stream(self):
        """Disconnects from the Mumble server"""
        if self._stopped:
            return
        try:
            self._mumble.stop()
        except AttributeError:
            if self._mumble.control_socket is not None:
                raise
            LOGGER.debug('Mumble connection has no control socket to close.')
        self._stopped = True

    async def play(self, output_bytes: AudioReadableStream, segment_id: int | None = None):
        """Streams in-memory audio data from output_bytes to a Mumble server.

        Args:
            output_bytes (AudioReadableStream): The audio stream to play.
        """
        LOGGER.debug('Streaming to Mumble started...')

        try:
            data = output_bytes.read()
            if not data:
                return
            if self._mumble.sound_output is None:
                LOGGER.warning('Mumble sound_output not initialized yet. Skipping audio.')
                return
            # pymumble buffers and paces the audio itself.
            self._mumble.sound_output.add_sound(data)
        except Exception as e:
            LOGGER.error(f'Error during Mumble playback: {e}', exc_info=True)
        finally:
            LOGGER.debug('Streaming completed.')

    async def play_live(self, pcm: bytes, max_buffer_s: float) -> None:
        from pymumble_py3.constants import PYMUMBLE_SAMPLERATE

        sender = self._mumble.sound_output
        if sender is None or self._mumble.connected != PYMUMBLE_CONN_STATE_CONNECTED:
            raise ConnectionError('Mumble original audio connection is not ready.')
        max_bytes = int(max_buffer_s * PYMUMBLE_SAMPLERATE) * 2
        if max_bytes <= 0:
            LOGGER.warning('Dropping stale Mumble original audio.')
            return
        if sender.get_buffer_size() + len(pcm) / (2 * PYMUMBLE_SAMPLERATE) > max_buffer_s:
            sender.clear_buffer()
            LOGGER.warning('Mumble original audio buffer exceeded the live budget; discarded old audio.')
        sender.add_sound(pcm[-max_bytes:])

    def _move_to_channel(self):
        """Moves to the specified channel."""

        LOGGER.debug(f'Move to channel {self._channel_name}')
        # Split the channel path
        channel_path = self._channel_name.split('/')

        if len(channel_path) > 2:
            raise ValueError('Invalid channel path. Only one subchannel is supported')

        channel = None

        if len(channel_path) == 1:
            main_channel_name = channel_path[0]
            channel = self._mumble.channels.find_by_name(main_channel_name)

        else:
            channel = self._mumble.channels.find_by_tree([channel_name for channel_name in channel_path])

        # Now move to the channel
        channel.move_in()
