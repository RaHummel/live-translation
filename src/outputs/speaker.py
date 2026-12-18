import asyncio
import contextlib
import logging
import queue
import threading
from array import array
from typing import Iterable, List, Mapping, Optional

import sounddevice

from config.model.config_models import OutputSettings
from core.interfaces import AudioReadableStream, SoundOutput
from utils.audio_devices import get_audio_device, list_audio_devices, wasapi_settings

LOGGER = logging.getLogger(__name__)


def speaker_channel_mapping(output_settings: OutputSettings, languages: Iterable[str]) -> dict[str, int]:
    """Select and validate the active routing shared by startup probing and playback."""
    target_languages = list(languages)
    if not target_languages:
        raise ValueError('Speaker output requires at least one target language.')
    configured = output_settings.speaker_settings.language_channel_mapping
    if len(target_languages) == 1 and target_languages[0] not in configured:
        mapping = {target_languages[0]: 1}
    else:
        missing = [language for language in target_languages if language not in configured]
        if missing:
            raise ValueError('Missing speaker output channel mapping for: ' + ', '.join(sorted(missing)))
        mapping = {language: configured[language] for language in target_languages}
    validate_speaker_mapping(mapping)
    return mapping


def validate_speaker_mapping(mapping: Mapping[str, int]) -> None:
    if not mapping:
        raise ValueError('Speaker output requires at least one language channel mapping.')
    channels = list(mapping.values())
    if any(type(channel) is not int or channel < 1 for channel in channels):
        raise ValueError('Speaker output channel numbers must be positive integers.')
    if len(set(channels)) != len(channels):
        raise ValueError('Each speaker target language must use a different output channel.')


class SpeakerRouter:
    """Routes mono PCM streams to distinct channels of one physical output device."""

    _sample_width = 2

    def __init__(self, output_settings: OutputSettings, language_channel_mapping: Mapping[str, int]):
        self._output_settings = output_settings
        self._sample_rate = output_settings.require_sample_rate()
        self._output_device = self._get_output_device(self._output_settings.speaker_settings.output_device_index)
        self._device_index = int(self._output_device['index'])
        self._language_channel_mapping = dict(language_channel_mapping)
        self._validate_mapping()
        self._stream_channels = max(self._language_channel_mapping.values())
        self._queues: dict[str, queue.Queue[bytes]] = {
            language: queue.Queue(maxsize=64) for language in self._language_channel_mapping
        }
        self._pending: dict[str, bytearray] = {language: bytearray() for language in self._language_channel_mapping}
        self._space_waiters: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}
        block_samples = self._output_settings.chunk_len * self._stream_channels
        self._silence_bytes = b'\x00' * (block_samples * self._sample_width)
        self._zero_samples = array('h', [0]) * block_samples
        self._mix_buffer = array('h', [0]) * block_samples
        self._audio_stream: Optional[sounddevice.RawOutputStream] = None
        self._state_lock = threading.Lock()
        self._stopped = False

        LOGGER.debug(
            'Speaker router for device "%s" (index: %d) initialized with mapping %s.',
            self._output_device['name'],
            self._device_index,
            self._language_channel_mapping,
        )

    async def play(self, language: str, output_stream: AudioReadableStream) -> None:
        """Read one in-memory TTS stream and enqueue its mono PCM chunks for *language*."""
        if language not in self._queues:
            raise ValueError(f'No speaker channel configured for language "{language}".')
        self._ensure_audio_stream_initialized()
        chunk_bytes = self._output_settings.chunk_len * self._sample_width
        try:
            data = output_stream.read()
            for offset in range(0, len(data), chunk_bytes):
                if self._stopped:
                    break
                await self._put_chunk(language, data[offset : offset + chunk_bytes])
        except asyncio.CancelledError:
            LOGGER.debug('Speaker playback for %s was cancelled.', language)
            raise
        finally:
            try:
                output_stream.close()
            except Exception:
                LOGGER.debug('Could not close completed output stream.', exc_info=True)

    def stop(self) -> None:
        """Stop the shared hardware stream. Safe to call through every channel adapter."""
        with self._state_lock:
            if self._stopped:
                return
            self._stopped = True
            if self._audio_stream is not None:
                try:
                    self._audio_stream.stop()
                    self._audio_stream.close()
                finally:
                    self._audio_stream = None
            for audio_queue in self._queues.values():
                while True:
                    try:
                        audio_queue.get_nowait()
                    except queue.Empty:
                        break
            for pending in self._pending.values():
                pending.clear()
            for loop, event in list(self._space_waiters.values()):
                if not loop.is_closed():
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(event.set)
            self._space_waiters.clear()
            LOGGER.debug('Speaker router stopped.')

    async def _put_chunk(self, language: str, data: bytes) -> None:
        audio_queue = self._queues[language]
        chunk = bytes(data)
        while not self._stopped:
            try:
                audio_queue.put_nowait(chunk)
                return
            except queue.Full:
                loop = asyncio.get_running_loop()
                event = asyncio.Event()
                self._space_waiters[language] = (loop, event)
                try:
                    try:
                        audio_queue.put_nowait(chunk)
                        return
                    except queue.Full:
                        pass
                    await asyncio.wait_for(event.wait(), timeout=0.1)
                except asyncio.TimeoutError:
                    pass
                finally:
                    self._space_waiters.pop(language, None)

    def _ensure_audio_stream_initialized(self) -> sounddevice.RawOutputStream:
        """Lazily create and start the shared multi-channel output stream."""
        with self._state_lock:
            if self._stopped:
                raise RuntimeError('Speaker router has already been stopped.')
            if self._audio_stream is None:
                self._audio_stream = sounddevice.RawOutputStream(
                    samplerate=self._sample_rate,
                    blocksize=self._output_settings.chunk_len,
                    device=self._device_index,
                    channels=self._stream_channels,
                    dtype='int16',
                    callback=self._audio_callback,
                    extra_settings=wasapi_settings(self._output_device, self._sample_rate),
                )
                self._audio_stream.start()
                LOGGER.debug('Speaker output stream initialized and started.')
        return self._audio_stream

    def _audio_callback(self, outdata, frames: int, _time_info=None, status=None) -> None:
        if status:
            LOGGER.warning('Speaker stream status: %s', status)

        bytes_needed = frames * self._sample_width
        channels = self._stream_channels
        has_audio = False
        output_samples: array[int] | None = None
        output_view: memoryview | None = None

        for language, one_based_channel in self._language_channel_mapping.items():
            raw_pcm = self._take_bytes(language, bytes_needed)
            aligned_len = len(raw_pcm) - (len(raw_pcm) % self._sample_width)
            if aligned_len <= 0:
                continue
            if not has_audio:
                has_audio = True
                if len(outdata) == len(self._silence_bytes):
                    self._mix_buffer[:] = self._zero_samples
                    output_samples = self._mix_buffer
                else:
                    output_samples = array('h', b'\x00' * len(outdata))
                output_view = memoryview(output_samples)

            samples_view = memoryview(raw_pcm)[:aligned_len].cast('h')
            start = one_based_channel - 1
            assert output_view is not None
            output_view[start : start + len(samples_view) * channels : channels] = samples_view

        if not has_audio:
            outdata[:] = self._silence_bytes if len(outdata) == len(self._silence_bytes) else b'\x00' * len(outdata)
            return

        assert output_samples is not None
        outdata[:] = memoryview(output_samples).cast('B')

    def _take_bytes(self, language: str, count: int) -> bytes:
        pending = self._pending[language]
        audio_queue = self._queues[language]
        popped = False
        while len(pending) < count:
            try:
                pending.extend(audio_queue.get_nowait())
                popped = True
            except queue.Empty:
                break

        if popped and (waiter := self._space_waiters.get(language)) is not None:
            loop, event = waiter
            if not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(event.set)

        if not pending:
            return b''
        result = bytes(pending[:count])
        del pending[:count]
        return result

    def _validate_mapping(self) -> None:
        validate_speaker_mapping(self._language_channel_mapping)
        channels = list(self._language_channel_mapping.values())
        max_output_channels = int(self._output_device['max_output_channels'])
        if max(channels) > max_output_channels:
            raise ValueError(
                f'Output device "{self._output_device["name"]}" supports {max_output_channels} channels, '
                f'but channel {max(channels)} is configured.'
            )

    def _get_output_device(self, device_index: Optional[int]) -> Mapping:
        """Verify the pinned runtime device without selecting a new default."""
        return get_audio_device(device_index, 'output', allow_fallback=False)


class Speaker(SoundOutput):
    """Language-specific adapter backed by a shared :class:`SpeakerRouter`."""

    def __init__(
        self,
        output_settings: OutputSettings,
        language: str = '__default__',
        router: Optional[SpeakerRouter] = None,
    ):
        self._language = language
        channel = output_settings.speaker_settings.language_channel_mapping.get(language, 1)
        self._router = router or SpeakerRouter(output_settings, {language: channel})
        self._play_lock = asyncio.Lock()

    async def play(self, output_stream: AudioReadableStream, segment_id: Optional[int] = None) -> None:
        async with self._play_lock:
            await self._router.play(self._language, output_stream)

    def stop_audio_stream(self) -> None:
        self._router.stop()

    @staticmethod
    def list_output_devices(all_apis: bool = True) -> List[Mapping]:
        """Lists available output devices; ``all_apis=False`` keeps one entry per device on Windows."""
        return list_audio_devices('output', all_apis=all_apis)


def create_speaker_outputs(output_settings: OutputSettings, languages: Iterable[str]) -> dict[str, SoundOutput]:
    """Create one language adapter per target over a shared hardware stream."""
    target_languages = list(languages)
    active_mapping = speaker_channel_mapping(output_settings, target_languages)
    router = SpeakerRouter(output_settings, active_mapping)
    return {language: Speaker(output_settings, language=language, router=router) for language in target_languages}
