import asyncio
import logging
import time
from asyncio import AbstractEventLoop, Event
from typing import AsyncGenerator, List, Mapping, Optional

import sounddevice

from config.model.config_models import InputSettings
from constants import SOURCE_AUDIO_MAX_BUFFER_S
from core.interfaces import SoundInput
from utils.audio_devices import get_audio_device, list_audio_devices

LOGGER = logging.getLogger(__name__)


class Microphone(SoundInput):
    def __init__(self, input_settings: InputSettings):
        """Initializes the Microphone instance.

        Args:
            input_settings (InputSetting): Input settings object.
        """
        self._input_settings = input_settings
        self._audio_stream: Optional[sounddevice.RawInputStream] = None
        self._loop: Optional[AbstractEventLoop] = None
        self._input_queue: asyncio.Queue[bytes | tuple[float, bytes]] = asyncio.Queue(maxsize=100)
        self._live_audio = False
        self._capture_time: float | None = None

        self._input_device_info = self._get_input_device(self._input_settings.input_device_index)
        if self._input_settings.input_channels > self._input_device_info['max_input_channels']:
            raise ValueError(
                f'Input device supports {self._input_device_info["max_input_channels"]} channels, '
                f'but {self._input_settings.input_channels} were requested.'
            )
        # Use ~100ms audio chunks to reduce end-of-utterance latency for streaming STT.
        self._buffer_frames = int(self._input_settings.input_sample_rate / 10)

    async def get_audio_stream(self, shutdown_event: Event) -> AsyncGenerator[bytes, None]:
        """Streams audio from the microphone to an asyncio.Queue.

        Yields:
            bytes: Audio data chunks.
        """
        self._loop = asyncio.get_running_loop()
        try:
            self._audio_stream = sounddevice.RawInputStream(
                dtype='int16',
                channels=self._input_settings.input_channels,
                samplerate=self._input_settings.input_sample_rate,
                blocksize=self._buffer_frames,
                device=self._input_device_info['index'],
                callback=self._callback,
            )
            self._audio_stream.start()
        except sounddevice.PortAudioError as error:
            if self._audio_stream is not None:
                try:
                    self._audio_stream.close()
                except sounddevice.PortAudioError as cleanup_error:
                    LOGGER.warning('Could not close the failed microphone stream: %s', cleanup_error)
                finally:
                    self._audio_stream = None
            raise RuntimeError(
                f'Could not open input device "{self._input_device_info["name"]}" '
                f'at {self._input_settings.input_sample_rate} Hz. Try another microphone/host API '
                'or choose a rate supported by the device in Advanced Settings.'
            ) from error

        LOGGER.debug('Audio stream started with device: %s', self._input_device_info['name'])

        try:
            while not shutdown_event.is_set():
                indata = await self._input_queue.get()
                if isinstance(indata, tuple):
                    captured_at, data = indata
                    if time.monotonic() - captured_at >= SOURCE_AUDIO_MAX_BUFFER_S:
                        LOGGER.warning('Dropping stale microphone audio from the live capture queue.')
                        continue
                    self._capture_time = captured_at
                    yield data
                else:
                    yield indata
        except asyncio.CancelledError:
            LOGGER.debug('Audio stream cancelled.')

    def stop_audio_stream(self):
        """Stops and closes the sounddevice input stream."""

        if self._audio_stream is None:
            LOGGER.warning('Audio stream was not initialized.')
        else:
            self._audio_stream.stop()
            self._audio_stream.close()

        self._audio_stream = None
        LOGGER.debug('Microphone stream stopped.')

    def _callback(self, indata, _frames=None, _time_info=None, status=None) -> None:
        """Callback function for the audio stream.
        Args:
            indata (bytes): The audio data chunk.
        """
        if status:
            LOGGER.warning('Microphone stream status: %s', status)
        if self._loop is None:
            return

        data = bytes(indata)
        if self._live_audio:
            duration = len(data) / (2 * self._input_settings.input_sample_rate * self._input_settings.input_channels)
            self._loop.call_soon_threadsafe(self._enqueue_live_audio, time.monotonic() - duration, data)
        else:
            self._loop.call_soon_threadsafe(self._enqueue_audio, data)

    def enable_live_audio(self) -> None:
        self._live_audio = True
        self._input_queue = asyncio.Queue(maxsize=5)

    @property
    def audio_capture_time(self) -> float | None:
        return self._capture_time

    def _enqueue_live_audio(self, captured_at: float, data: bytes) -> None:
        if time.monotonic() - captured_at >= SOURCE_AUDIO_MAX_BUFFER_S:
            LOGGER.warning('Dropping stale microphone callback audio.')
            return
        if self._input_queue.full():
            self._input_queue.get_nowait()
            LOGGER.warning('Live microphone queue is full; discarded oldest audio.')
        self._input_queue.put_nowait((captured_at, data))

    def _enqueue_audio(self, data: bytes) -> None:
        if self._input_queue.full():
            LOGGER.warning('Input audio queue is full, dropping audio chunk.')
            return
        self._input_queue.put_nowait(data)

    def _get_input_device(self, device_index: Optional[int]) -> Mapping:
        """Gets the input device information by index (preferred) or name.

        Args:
            device_name (Optional[str]): The name of the input device.
            device_index (Optional[int]): The index of the input device.

        Returns:
            Mapping: The input device information.
        """
        return get_audio_device(device_index, 'input')

    @staticmethod
    def list_input_devices(group_host_apis: bool = True) -> List[Mapping]:
        """Lists input devices, optionally grouping Windows host API variants.

        Returns:
            List[Mapping]: A list of input device information dictionaries.
        """
        return list_audio_devices('input', group_host_apis=group_host_apis)
