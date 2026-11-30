import logging
import threading
import time

import opuslib

from config.model.config_models import OutputSettings
from constants import MEDIAMTX_RTSP_PORT
from sound_outputs.rtsp_publisher import OPUS_RTP_CLOCK_RATE, RtspOpusPublisher
from translation import AudioReadableStream, SoundOutput

LOGGER = logging.getLogger(__name__)

FRAME_MS = 20
_OPUS_BITRATE = 32000
_RECONNECT_INTERVAL_S = 2.0
# If the sender falls behind by more than this, the clock is re-synced instead of bursting.
_MAX_LAG_S = 0.2


class WebRTCOutput(SoundOutput):
    """Streams translated speech for one language as Opus/RTP to the local MediaMTX server.

    MediaMTX then makes the stream available to browsers via WebRTC (WHEP) under
    the path named after the language code. Audio is paced in real time by a
    background sender thread; while there is no speech, encoded silence is sent so
    the stream stays alive and the listeners' jitter buffers remain stable.
    """

    def __init__(
        self,
        output_settings: OutputSettings,
        language: str,
        host: str = '127.0.0.1',
        port: int = MEDIAMTX_RTSP_PORT,
        publisher: RtspOpusPublisher | None = None,
    ):
        self._language = language
        self._sample_rate = output_settings.output_sample_rate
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
            self._thread.join(timeout=2)
            self._thread = None
        self._publisher.close()
        with self._buffer_lock:
            self._buffer.clear()

    async def play(self, output_bytes: AudioReadableStream) -> None:
        """Queues 16 bit mono PCM for streaming. Returns immediately; pacing happens in the sender thread."""
        try:
            data = output_bytes.read()
            if not data:
                return
            if len(data) % 2:
                data = data[:-1]
            with self._buffer_lock:
                self._buffer.extend(data)
        except Exception as e:
            LOGGER.error(f'Error queueing WebRTC audio for {self._language}: {e}', exc_info=True)

    def buffered_seconds(self) -> float:
        with self._buffer_lock:
            return len(self._buffer) / 2 / self._sample_rate

    def _next_frame(self) -> bytes | None:
        """Pop the next PCM frame from the buffer (zero padded), or None if no speech is queued."""
        with self._buffer_lock:
            if not self._buffer:
                return None
            frame = bytes(self._buffer[: self._frame_bytes])
            del self._buffer[: self._frame_bytes]
        if len(frame) < self._frame_bytes:
            frame += b'\x00' * (self._frame_bytes - len(frame))
        return frame

    def _send_frame(self, was_speaking: bool) -> bool:
        """Encode and send one 20 ms frame. Returns whether this frame contained speech."""
        pcm = self._next_frame()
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

            try:
                was_speaking = self._send_frame(was_speaking)
                self._publisher.drain_incoming()
            except Exception as e:
                LOGGER.error('WebRTC output for %s lost connection: %s', self._language, e)
                self._publisher.close()
                continue

            next_tick += frame_s
            delay = next_tick - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -_MAX_LAG_S:
                next_tick = time.monotonic()
