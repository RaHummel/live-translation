import logging
import threading
import time
from collections import deque
from typing import Callable

import opuslib

from config.model.config_models import OutputSettings
from constants import MEDIAMTX_RTSP_PORT, OPUS_INPUT_RATES
from core.interfaces import AudioReadableStream, LiveSoundOutput
from outputs.rtsp_publisher import OPUS_RTP_CLOCK_RATE, RtspOpusPublisher

LOGGER = logging.getLogger(__name__)

FRAME_MS = 20
_OPUS_BITRATE = 32000
_RECONNECT_INTERVAL_S = 2.0
# If the sender falls behind by more than this, the clock is re-synced instead of bursting.
_MAX_LAG_S = 0.2

PlaybackCallback = Callable[[str, int | None], None]


class WebRTCOutput(LiveSoundOutput):
    """Streams translated speech for one language as Opus/RTP to the local MediaMTX server.

    MediaMTX then makes the stream available to browsers via WebRTC (WHEP) under
    the path named after the language code. Audio is paced in real time by a
    background sender thread; while there is no speech, encoded silence is sent so
    the stream stays alive and the listeners' jitter buffers remain stable.

    If ``on_playback`` is given, it is called from the sender thread with the id of the
    segment (see :meth:`play`) whose audio is being sent, whenever that changes (``None``
    while silent). It must not block.
    """

    def __init__(
        self,
        output_settings: OutputSettings,
        language: str,
        host: str = '127.0.0.1',
        port: int = MEDIAMTX_RTSP_PORT,
        publisher: RtspOpusPublisher | None = None,
        on_playback: PlaybackCallback | None = None,
    ):
        self._language = language
        self._sample_rate = output_settings.require_sample_rate()
        if self._sample_rate not in OPUS_INPUT_RATES:
            raise ValueError('WebRTC output requires an Opus-compatible PCM sample rate.')
        self._frame_samples = self._sample_rate * FRAME_MS // 1000
        self._frame_bytes = self._frame_samples * 2  # 16 bit mono
        self._timestamp_step = OPUS_RTP_CLOCK_RATE * FRAME_MS // 1000
        self._silence = b'\x00' * self._frame_bytes

        self._encoder = opuslib.Encoder(self._sample_rate, 1, opuslib.APPLICATION_VOIP)
        self._encoder.bitrate = _OPUS_BITRATE

        self._publisher = publisher or RtspOpusPublisher(host, port, language)
        self._buffer = bytearray()
        self._buffer_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._timestamp = 0
        self._live_chunks: deque[tuple[float, int]] = deque()
        self._on_playback = on_playback
        # Segment markers as (start, end, segment_id) in absolute byte positions of the stream;
        # `_consumed` counts all bytes ever removed from the buffer (sent or discarded).
        self._segments: deque[tuple[int, int, int]] = deque()
        self._consumed = 0
        self._playing_id: int | None = None
        LOGGER.debug('WebRTC output initialized for %s', language)

    @property
    def language(self) -> str:
        return self._language

    def connect(self) -> None:
        """Connects to MediaMTX and starts the real-time sender thread."""
        try:
            self._publisher.connect()
        except Exception as e:
            raise ConnectionError(
                f'Could not publish "{self._language}" to the WebRTC server. Is the server running? ({e})'
            ) from e

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f'WebRTCOutput-{self._language}')
        self._thread.start()

    def stop_audio_stream(self) -> None:
        """Stops the sender thread and tears down the RTSP session."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=6)
            if self._thread.is_alive():
                self._publisher.close()
                raise RuntimeError(f'WebRTC sender for {self._language} did not stop.')
            self._thread = None
        else:
            self._publisher.close()
        with self._buffer_lock:
            self._discard_buffer_bytes(len(self._buffer))
            self._live_chunks.clear()
            self._segments.clear()
        self._report_playing(None)

    async def play(self, output_bytes: AudioReadableStream, segment_id: int | None = None) -> None:
        """Queues 16 bit mono PCM for streaming. Returns immediately; pacing happens in the sender thread."""
        try:
            data = output_bytes.read()
            if not data:
                return
            if len(data) % 2:
                data = data[:-1]
            with self._buffer_lock:
                if segment_id is not None and self._on_playback is not None:
                    start = self._consumed + len(self._buffer)
                    self._segments.append((start, start + len(data), segment_id))
                self._buffer.extend(data)
        except Exception as e:
            LOGGER.error(f'Error queueing WebRTC audio for {self._language}: {e}', exc_info=True)

    def buffered_seconds(self) -> float:
        with self._buffer_lock:
            return len(self._buffer) / 2 / self._sample_rate

    async def play_live(self, pcm: bytes, max_buffer_s: float) -> None:
        if len(pcm) % 2:
            raise ValueError('Original audio must contain complete 16-bit PCM samples.')
        max_bytes = max(0, int(max_buffer_s * self._sample_rate) * 2)
        with self._buffer_lock:
            if pcm:
                self._live_chunks.append((time.monotonic() + max_buffer_s, len(pcm)))
            self._buffer.extend(pcm)
            excess = len(self._buffer) - max_bytes
            if excess > 0:
                self._discard_buffer_bytes(excess)
                LOGGER.warning('WebRTC original audio buffer exceeded the live budget; discarded old audio.')

    def _discard_buffer_bytes(self, count: int) -> None:
        count = min(count, len(self._buffer))
        del self._buffer[:count]
        self._consumed += count
        while self._live_chunks and count:
            deadline, size = self._live_chunks.popleft()
            if size > count:
                self._live_chunks.appendleft((deadline + count / (2 * self._sample_rate), size - count))
                break
            count -= size

    def _next_frame(self) -> bytes | None:
        """Pop the next PCM frame from the buffer (zero padded), or None if no speech is queued."""
        return self._next_frame_with_segment()[0]

    def _next_frame_with_segment(self) -> tuple[bytes | None, int | None]:
        """Like :meth:`_next_frame`, but also returns the id of the segment the frame starts in, if known."""
        with self._buffer_lock:
            while self._live_chunks and time.monotonic() >= self._live_chunks[0][0]:
                self._discard_buffer_bytes(self._live_chunks[0][1])
                LOGGER.warning('Discarded stale WebRTC original audio before sending.')
            if not self._buffer:
                self._segments.clear()
                return None, None
            frame_start = self._consumed
            while self._segments and self._segments[0][1] <= frame_start:
                self._segments.popleft()
            segment_id = None
            if self._segments and self._segments[0][0] <= frame_start:
                segment_id = self._segments[0][2]
            frame = bytes(self._buffer[: self._frame_bytes])
            self._discard_buffer_bytes(len(frame))
        if len(frame) < self._frame_bytes:
            frame += b'\x00' * (self._frame_bytes - len(frame))
        return frame, segment_id

    def _report_playing(self, segment_id: int | None) -> None:
        if segment_id == self._playing_id or self._on_playback is None:
            return
        self._playing_id = segment_id
        try:
            self._on_playback(self._language, segment_id)
        except Exception as e:
            LOGGER.error('WebRTC playback callback for %s failed: %s', self._language, e)

    def _send_frame(self, was_speaking: bool) -> bool:
        """Encode and send one 20 ms frame. Returns whether this frame contained speech."""
        pcm, segment_id = self._next_frame_with_segment()
        self._report_playing(segment_id)
        speaking = pcm is not None
        encoded = self._encoder.encode(pcm if pcm is not None else self._silence, self._frame_samples)
        # Marker bit flags the first packet of a talkspurt (RFC 3551).
        self._publisher.send_opus(encoded, self._timestamp, marker=speaking and not was_speaking)
        self._timestamp = (self._timestamp + self._timestamp_step) & 0xFFFFFFFF
        return speaking

    def _run(self) -> None:
        frame_s = FRAME_MS / 1000
        next_tick = time.monotonic()
        was_speaking = False
        last_reconnect = 0.0

        while not self._stop_event.is_set():
            if not self._publisher.connected:
                now = time.monotonic()
                if now - last_reconnect < _RECONNECT_INTERVAL_S:
                    time.sleep(0.1)
                    continue
                last_reconnect = now
                try:
                    self._publisher.connect()
                    next_tick = time.monotonic()
                    LOGGER.info('WebRTC output for %s reconnected.', self._language)
                except Exception as e:
                    LOGGER.warning('WebRTC output for %s: reconnect failed: %s', self._language, e)
                    continue

            if self._stop_event.is_set():
                break
            try:
                was_speaking = self._send_frame(was_speaking)
                self._publisher.drain_incoming()
            except Exception as e:
                if not self._stop_event.is_set():
                    LOGGER.error('WebRTC output for %s lost connection: %s', self._language, e)
                self._publisher.close()
                continue

            next_tick += frame_s
            delay = next_tick - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -_MAX_LAG_S:
                next_tick = time.monotonic()
        self._publisher.close()
