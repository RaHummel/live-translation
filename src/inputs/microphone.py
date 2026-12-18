import asyncio
import contextlib
import logging
import time
from asyncio import AbstractEventLoop, Event
from typing import AsyncGenerator, List, Mapping, Optional

import sounddevice

from config.model.config_models import InputSettings
from constants import SOURCE_AUDIO_MAX_BUFFER_S
from core.interfaces import SoundInput
from utils.audio_devices import get_audio_device, list_audio_devices, wasapi_settings

LOGGER = logging.getLogger(__name__)


class Microphone(SoundInput):
    def __init__(self, input_settings: InputSettings):
        """Initializes the Microphone instance.

        Args:
            input_settings (InputSetting): Input settings object.
        """
        self._input_settings = input_settings
        self._sample_rate = input_settings.require_sample_rate()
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
        # Use ~100ms audio chunks by default for streaming STT; enable_live_audio() switches to 20ms.
        self._buffer_frames = int(self._sample_rate / 10)

    async def get_audio_stream(self, shutdown_event: Event) -> AsyncGenerator[bytes, None]:
        """Streams audio from the microphone to an asyncio.Queue.

        Yields:
            bytes: Audio data chunks.
        """
        self._loop = asyncio.get_running_loop()
        self._audio_stream = self._start_input_stream()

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

    def _start_input_stream(self) -> sounddevice.RawInputStream:
        stream_kwargs = {
            'dtype': 'int16',
            'channels': self._input_settings.input_channels,
            'samplerate': self._sample_rate,
            'blocksize': self._buffer_frames,
            'device': self._input_device_info['index'],
            'callback': self._callback,
            'extra_settings': wasapi_settings(self._input_device_info, self._sample_rate),
        }
        stream = None
        try:
            stream = sounddevice.RawInputStream(**stream_kwargs, latency='low')
            stream.start()
            return stream
        except sounddevice.PortAudioError as e:
            LOGGER.warning('Low-latency microphone stream failed (%s); falling back to default latency.', e)
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
            stream = sounddevice.RawInputStream(**stream_kwargs)
            stream.start()
            return stream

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
        try:
            if self._live_audio:
                bytes_per_sec = 2 * self._sample_rate * self._input_settings.input_channels
                duration = len(data) / bytes_per_sec
                self._loop.call_soon_threadsafe(self._enqueue_live_audio, time.monotonic() - duration, data)
            else:
                self._loop.call_soon_threadsafe(self._enqueue_audio, data)
        except RuntimeError:
            pass

    def enable_live_audio(self) -> None:
        self._live_audio = True
        self._buffer_frames = max(1, int(self._sample_rate / 50))
        self._input_queue = asyncio.Queue(maxsize=8)

    @property
    def audio_capture_time(self) -> float | None:
        return self._capture_time

    @property
    def stt_chunk_bytes(self) -> int:
        if not self._live_audio:
            return 0
        return int(self._sample_rate / 10) * self._input_settings.input_channels * 2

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
            device_index (Optional[int]): The index of the input device.

        Returns:
            Mapping: The input device information.
        """
        return get_audio_device(device_index, 'input', allow_fallback=False)

    @staticmethod
    def list_input_devices(all_apis: bool = True) -> List[Mapping]:
        """Lists available input devices; ``all_apis=False`` keeps one entry per device on Windows.

        Returns:
            List[Mapping]: A list of input device information dictionaries.
        """
        return list_audio_devices('input', all_apis=all_apis)
