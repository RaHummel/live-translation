"""Runs a translator with its sound input and outputs in a dedicated asyncio event loop."""

import asyncio
import logging
import threading
import time
from asyncio import AbstractEventLoop
from collections.abc import Callable
from typing import Dict, Optional

from constants import SOURCE_AUDIO_MAX_BUFFER_S
from core.interfaces import LiveSoundOutput, SoundInput, SoundOutput, Translator

LOGGER = logging.getLogger(__name__)


class TranslationRunner:
    timeout: float = 5.0  # Timeout for stopping the translation process

    def __init__(
        self,
        translator: Translator | None,
        sound_input: SoundInput,
        target_language_mapping: Dict[str, SoundOutput],
        source_output: LiveSoundOutput | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        """Initializes the TranslationRunner instance."""
        self._translator = translator
        self._sound_input = sound_input
        self._target_language_mapping = target_language_mapping
        self._source_output = source_output
        self._on_error = on_error
        self.error: str | None = None

        self._loop: Optional[AbstractEventLoop] = None
        self._main_task: Optional[asyncio.Task] = None
        self._shutdown_event: asyncio.Event = asyncio.Event()
        self._stop_requested = threading.Event()

    def run(self):
        """Starts the translation process in a new asyncio event loop running in a background thread."""
        LOGGER.debug('Starting a new asyncio event loop in a background thread.')
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._shutdown_event.clear()
        if self._stop_requested.is_set():
            self._shutdown_event.set()

        try:
            self._loop.run_until_complete(self._run_translation())
        except Exception as e:
            LOGGER.error(f'Translation loop encountered an error: {e}', exc_info=True)
            self.error = str(e)
            if self._on_error is not None:
                self._on_error(str(e))
        finally:
            LOGGER.debug('Asyncio event loop is shutting down.')
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()
            LOGGER.debug('Asyncio event loop closed.')

    def stop(self):
        """
        Stops the translation process.
        This method is called from the main GUI thread and must be thread-safe.
        """
        LOGGER.info('Stopping the translation process...')
        self._stop_requested.set()
        if self._loop and self._loop.is_running():
            try:
                self._loop.call_soon_threadsafe(self._shutdown_event.set)
            except RuntimeError:
                LOGGER.warning('Cannot stop translation: Loop is closed.')
                return
            LOGGER.debug('Cancellation scheduled for the main task.')

            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._wait_for_main_task(TranslationRunner.timeout), self._loop
                )
                future.result(TranslationRunner.timeout + 1)
            except Exception as e:
                LOGGER.warning(f'Exception while waiting for main task: {e}')
        else:
            LOGGER.warning('Cannot stop translation: Loop is not running.')

    async def _run_translation(self):
        """Single async entry point: runs the full translation pipeline and cleans up on exit."""
        self._main_task = asyncio.current_task()
        LOGGER.info('Translation process started.')
        exc_raised = False
        try:
            if self._shutdown_event.is_set():
                return
            if self._source_output is not None:
                await self._run_live_audio()
            elif self._translator is not None:
                await self._translator.start_translation(
                    language_to_output=self._target_language_mapping,
                    mic_stream=self._sound_input.get_audio_stream(self._shutdown_event),
                    shutdown_event=self._shutdown_event,
                )
            else:
                raise ValueError('No translator or original audio output was configured.')
            LOGGER.info('Translation process completed successfully.')
        except asyncio.CancelledError:
            LOGGER.debug('Main translation task was cancelled.')
        except BaseException:
            exc_raised = True
            raise
        finally:
            try:
                self._clean_up()
            except Exception as cleanup_error:
                if exc_raised or self._stop_requested.is_set():
                    LOGGER.warning('Cleanup error during shutdown: %s', cleanup_error)
                else:
                    raise

    async def _run_live_audio(self) -> None:
        self._sound_input.enable_live_audio()
        source_queue: asyncio.Queue[tuple[float, bytes] | None] = asyncio.Queue(maxsize=8)
        translation_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=100)
        stt_target_bytes = self._sound_input.stt_chunk_bytes

        def enqueue_translation(pcm: bytes | None, at_end: bool = False) -> None:
            if translation_queue.full():
                translation_queue.get_nowait()
                if at_end:
                    LOGGER.warning('Transcription queue is full at capture end; discarded oldest audio.')
                else:
                    LOGGER.warning('Transcription queue is full; discarded oldest audio.')
            translation_queue.put_nowait(pcm)

        async def capture() -> None:
            stt_buffer = bytearray()
            stt_buffer_started_at: float | None = None
            async for pcm in self._sound_input.get_audio_stream(self._shutdown_event):
                if self._shutdown_event.is_set():
                    break
                if len(pcm) % 2:
                    raise ValueError('Microphone original audio contains an incomplete 16-bit sample.')
                captured_at = self._sound_input.audio_capture_time
                if captured_at is None:
                    captured_at = time.monotonic()
                if source_queue.full():
                    source_queue.get_nowait()
                    LOGGER.warning('Original audio queue is full; discarded oldest audio.')
                source_queue.put_nowait((captured_at, pcm))
                if self._translator is not None:
                    if stt_target_bytes > 0:
                        if not stt_buffer:
                            stt_buffer_started_at = time.monotonic()
                        stt_buffer.extend(pcm)
                        if len(stt_buffer) >= stt_target_bytes or (
                            stt_buffer_started_at is not None and time.monotonic() - stt_buffer_started_at >= 0.12
                        ):
                            enqueue_translation(bytes(stt_buffer))
                            stt_buffer.clear()
                            stt_buffer_started_at = None
                    else:
                        enqueue_translation(pcm)
            await source_queue.put(None)
            if self._translator is not None:
                if stt_buffer:
                    enqueue_translation(bytes(stt_buffer), at_end=True)
                enqueue_translation(None, at_end=True)

        async def original_audio() -> None:
            while (item := await source_queue.get()) is not None:
                captured_at, pcm = item
                budget = SOURCE_AUDIO_MAX_BUFFER_S - (time.monotonic() - captured_at)
                if budget <= 0:
                    LOGGER.warning('Dropping stale original audio before playback.')
                    continue
                assert self._source_output is not None
                await self._source_output.play_live(pcm, budget)

        async def translation_stream():
            while (pcm := await translation_queue.get()) is not None:
                yield pcm

        capture_task = asyncio.create_task(capture(), name='OriginalAudioCapture')
        playback_task = asyncio.create_task(original_audio(), name='OriginalAudioPlayback')
        shutdown_wait_task = asyncio.create_task(self._shutdown_event.wait(), name='OriginalAudioShutdown')
        tasks = [
            capture_task,
            playback_task,
            shutdown_wait_task,
        ]
        if self._translator is not None:
            translation_task = asyncio.create_task(
                self._translator.start_translation(
                    self._target_language_mapping, translation_stream(), self._shutdown_event
                ),
                name='OriginalAudioTranslation',
            )
            tasks.append(translation_task)
        else:
            translation_task = None
        pending = set(tasks)
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if translation_task in done and not self._shutdown_event.is_set() and not capture_task.done():
                    raise RuntimeError('Translation provider stopped while microphone audio was still running.')
                if shutdown_wait_task in done:
                    break
                if translation_task is not None:
                    if translation_task in done:
                        break
                elif playback_task in done:
                    break
        finally:
            self._shutdown_event.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _wait_for_main_task(self, timeout: float):
        if self._main_task and not self._main_task.done():
            try:
                await asyncio.wait_for(self._main_task, timeout=timeout)
                LOGGER.debug('Main task finished gracefully.')
            except asyncio.TimeoutError:
                LOGGER.warning('Main task did not finish in time, cancelling...')
                self._main_task.cancel()
                try:
                    await self._main_task
                except asyncio.CancelledError:
                    LOGGER.debug('Main task was force-cancelled.')

    def _clean_up(self):
        """Performs all the necessary cleanup actions. Ensures resources are closed gracefully."""
        LOGGER.debug('Cleaning up all components...')
        components: list[SoundInput | SoundOutput] = [self._sound_input, *self._target_language_mapping.values()]
        if self._source_output is not None:
            components.append(self._source_output)
        errors: list[Exception] = []
        for component in components:
            try:
                component.stop_audio_stream()
            except Exception as error:
                LOGGER.error('Failed to clean up %s: %s', type(component).__name__, error, exc_info=True)
                errors.append(error)
        if errors:
            raise ExceptionGroup('Audio cleanup failed', errors)

        LOGGER.debug('All components have been cleaned up.')
