"""Abstract interfaces connecting audio input, translation providers and audio outputs."""

import asyncio
from abc import ABC, abstractmethod
from typing import AsyncGenerator, Dict, Optional, Protocol


class AudioReadableStream(Protocol):
    def read(self, amt: Optional[int] = None) -> bytes:
        """Reads up to amt bytes from an audio stream-like source."""

    def close(self) -> None:
        """Closes the stream and frees related resources."""


class SoundInput(ABC):
    def enable_live_audio(self) -> None:
        """Enable bounded capture buffering for original audio, if supported."""
        return None

    @property
    def audio_capture_time(self) -> float | None:
        """Monotonic start time of the last yielded chunk, if available."""
        return None

    @property
    def stt_chunk_bytes(self) -> int:
        """Preferred chunk size in bytes for streaming STT, or 0 to forward chunks as-is."""
        return 0

    @abstractmethod
    def get_audio_stream(self, shutdown_event: asyncio.Event) -> AsyncGenerator[bytes, None]:
        """Gets the audio stream from the input device.

        Args:
            shutdown_event (asyncio.Event): An event to signal shutdown.
        Returns:
            AsyncGenerator[bytes, None]: An asynchronous generator yielding audio chunks.
        """

    @abstractmethod
    def stop_audio_stream(self):
        """Stops the audio stream and cleans up resources."""


class SoundOutput(ABC):
    @abstractmethod
    async def play(self, output_bytes: AudioReadableStream, segment_id: Optional[int] = None) -> None:
        """Plays the output audio bytes.

        Args:
            output_bytes (AudioReadableStream): The audio stream to play.
            segment_id (Optional[int]): Id of the translated text segment this audio belongs to.
                Outputs that can report playback progress use it; others ignore it.
        """

    @abstractmethod
    def stop_audio_stream(self) -> None:
        """Stops the audio stream and cleans up resources."""


class LiveSoundOutput(SoundOutput):
    @abstractmethod
    async def play_live(self, pcm: bytes, max_buffer_s: float) -> None:
        """Queue live PCM, keeping only recent audio within the remaining buffer budget."""


class Translator(ABC):
    @abstractmethod
    async def start_translation(
        self,
        language_to_output: Dict[str, SoundOutput],
        mic_stream: AsyncGenerator[bytes, None],
        shutdown_event: asyncio.Event,
    ) -> None:
        """Starts the translation process.

        Args:
            language_to_output: Dict[str, SoundOutput]: Mapping of target language code to SoundOutput.
            mic_stream (AsyncGenerator[bytes, None]): An asynchronous generator yielding audio chunks.
            shutdown_event (asyncio.Event): An event to signal shutdown.
        """
