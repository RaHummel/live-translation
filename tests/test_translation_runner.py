import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.interfaces import Translator
from core.translation_runner import TranslationRunner

from .stubs import SoundInputStub, SoundOutputStub


class TestTranslation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mock_translator = MagicMock(spec=Translator)
        self.stub_sound_input = SoundInputStub()
        self.stub_sound_output = SoundOutputStub()
        self.target_mapping = {'en': self.stub_sound_output}
        self.translation = TranslationRunner(
            translator=self.mock_translator,
            sound_input=self.stub_sound_input,
            target_language_mapping=self.target_mapping,
        )

    def test_init(self):
        self.assertEqual(self.translation._translator, self.mock_translator)
        self.assertEqual(self.translation._sound_input, self.stub_sound_input)
        self.assertEqual(self.translation._target_language_mapping, self.target_mapping)

    @patch('asyncio.new_event_loop')
    @patch('asyncio.set_event_loop')
    def test_run_success(self, mock_set_loop, mock_new_loop):
        mock_loop = MagicMock(spec=asyncio.AbstractEventLoop)
        mock_new_loop.return_value = mock_loop
        mock_loop.run_until_complete.return_value = None

        with patch.object(self.translation, '_run_translation', return_value=AsyncMock()):
            self.translation.run()

        self.assertTrue(mock_loop.close.called)

    @patch('asyncio.new_event_loop')
    @patch('asyncio.set_event_loop')
    @patch('core.translation_runner.LOGGER')
    def test_run_exception(self, mock_logger, mock_set_loop, mock_new_loop):
        mock_loop = MagicMock(spec=asyncio.AbstractEventLoop)
        mock_new_loop.return_value = mock_loop

        call_count = 0

        def side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError('Caught runtime error')
            return None

        mock_loop.run_until_complete.side_effect = side_effect

        self.translation.run()
        self.assertTrue(mock_loop.close.called)
        mock_logger.error.assert_called()

    async def test_run_translation_cancelled(self):
        """_run_translation handles CancelledError and calls _clean_up."""
        self.mock_translator.start_translation = AsyncMock(side_effect=asyncio.CancelledError())
        with patch.object(self.translation, '_clean_up') as mock_cleanup:
            await self.translation._run_translation()
            mock_cleanup.assert_called_once()

    async def test_run_translation(self):
        """_run_translation calls start_translation on the translator."""
        self.mock_translator.start_translation = AsyncMock()
        await self.translation._run_translation()
        self.assertTrue(self.mock_translator.start_translation.called)

    def test_stop_loop_not_running(self):
        self.translation._loop = None
        self.translation.stop()
        self.assertFalse(self.translation._shutdown_event.is_set())

    @patch('asyncio.run_coroutine_threadsafe')
    def test_stop_success(self, mock_run_coro):
        mock_loop = MagicMock(spec=asyncio.AbstractEventLoop)
        mock_loop.is_running.return_value = True
        self.translation._loop = mock_loop

        mock_future = MagicMock()
        mock_run_coro.return_value = mock_future

        self.translation.stop()
        mock_loop.call_soon_threadsafe.assert_called_once_with(self.translation._shutdown_event.set)

    @patch('asyncio.run_coroutine_threadsafe')
    def test_stop_timeout(self, mock_run_coro):
        mock_loop = MagicMock(spec=asyncio.AbstractEventLoop)
        mock_loop.is_running.return_value = True
        self.translation._loop = mock_loop

        mock_future = MagicMock()
        mock_future.result.side_effect = Exception('Timeout')
        mock_run_coro.return_value = mock_future

        self.translation.stop()
        mock_loop.call_soon_threadsafe.assert_called_once_with(self.translation._shutdown_event.set)

    @patch('asyncio.wait_for', new_callable=AsyncMock)
    async def test_wait_for_main_task_graceful(self, mock_wait):
        self.translation._main_task = asyncio.Future()
        await self.translation._wait_for_main_task(1.0)
        mock_wait.assert_called_once()

    def test_clean_up(self):
        self.translation._clean_up()
        self.assertTrue(self.stub_sound_input.stop_called)
        self.assertTrue(self.stub_sound_output.stop_called)

    def test_stop_ignores_closed_loop_runtime_error(self):
        mock_loop = MagicMock(spec=asyncio.AbstractEventLoop)
        mock_loop.is_running.return_value = True
        mock_loop.call_soon_threadsafe.side_effect = RuntimeError('Event loop is closed')
        self.translation._loop = mock_loop

        self.translation.stop()
        self.assertTrue(self.translation._stop_requested.is_set())

    async def test_run_live_audio_drains_translation_after_capture_ends(self):
        translated_chunks = []
        sound_input = MagicMock()
        sound_input.stt_chunk_bytes = 0
        sound_input.audio_capture_time = None

        async def audio_stream(_shutdown):
            yield b'\x01\x00'

        sound_input.get_audio_stream = audio_stream

        source_output = MagicMock()
        source_output.play_live = AsyncMock()

        translator = MagicMock(spec=Translator)

        async def slow_translate(_outputs, mic_stream, _shutdown):
            async for chunk in mic_stream:
                await asyncio.sleep(0.05)
                translated_chunks.append(chunk)

        translator.start_translation = slow_translate

        runner = TranslationRunner(translator, sound_input, {}, source_output)
        await asyncio.wait_for(runner._run_live_audio(), timeout=1.0)
        self.assertEqual(translated_chunks, [b'\x01\x00'])
