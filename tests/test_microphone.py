import asyncio
import unittest
from unittest.mock import MagicMock, patch

from config.model.config_models import InputSettings
from inputs.microphone import Microphone


class TestMicrophone(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.input_settings = InputSettings(
            input_device='default', input_device_index=0, input_sample_rate=16000, input_channels=1
        )
        self.device_patcher = patch(
            'inputs.microphone.get_audio_device',
            return_value={'index': 0, 'name': 'default_mic', 'max_input_channels': 2},
        )
        self.stream_patcher = patch('inputs.microphone.sounddevice.RawInputStream')
        self.mock_get_device = self.device_patcher.start()
        self.mock_stream_class = self.stream_patcher.start()
        self.addCleanup(self.device_patcher.stop)
        self.addCleanup(self.stream_patcher.stop)
        self.microphone = Microphone(self.input_settings)

    async def test_get_audio_stream(self):
        mock_stream = MagicMock()
        self.mock_stream_class.return_value = mock_stream
        shutdown_event = asyncio.Event()
        await self.microphone._input_queue.put(b'audio_chunk')
        generator = self.microphone.get_audio_stream(shutdown_event)

        item = await generator.__anext__()
        shutdown_event.set()
        await self.microphone._input_queue.put(b'stop')

        self.assertEqual(item, b'audio_chunk')
        with self.assertRaises(StopAsyncIteration):
            await generator.__anext__()
        mock_stream.start.assert_called_once()

    async def test_get_audio_stream_cancel(self):
        mock_stream = MagicMock()
        self.mock_stream_class.return_value = mock_stream
        shutdown_event = asyncio.Event()
        generator = self.microphone.get_audio_stream(shutdown_event)

        async def run_gen():
            async for _ in generator:
                pass

        task = asyncio.create_task(run_gen())
        await asyncio.sleep(0.01)
        task.cancel()
        await task

        mock_stream.start.assert_called_once()

    def test_stop_audio_stream(self):
        mock_stream = MagicMock()
        self.microphone._audio_stream = mock_stream

        self.microphone.stop_audio_stream()

        mock_stream.stop.assert_called_once()
        mock_stream.close.assert_called_once()

    def test_stop_audio_stream_without_stream(self):
        self.microphone._audio_stream = None
        self.microphone.stop_audio_stream()

    def test_callback_schedules_copied_data(self):
        self.microphone._loop = MagicMock()

        result = self.microphone._callback(bytearray(b'data'))

        self.assertIsNone(result)
        self.microphone._loop.call_soon_threadsafe.assert_called_once_with(self.microphone._enqueue_audio, b'data')

    def test_enqueue_audio_drops_chunk_when_queue_is_full(self):
        self.microphone._input_queue = asyncio.Queue(maxsize=1)
        self.microphone._input_queue.put_nowait(b'existing')

        self.microphone._enqueue_audio(b'data')

        self.assertEqual(self.microphone._input_queue.qsize(), 1)
        self.assertEqual(self.microphone._input_queue.get_nowait(), b'existing')

    def test_callback_without_event_loop_drops_data(self):
        self.microphone._loop = None
        self.assertIsNone(self.microphone._callback(b'data'))

    def test_get_input_device_delegates_to_shared_device_service(self):
        self.microphone._get_input_device(99)
        self.mock_get_device.assert_called_with(99, 'input', allow_fallback=False)

    def test_unresolved_automatic_rate_is_rejected(self):
        self.input_settings.input_sample_rate = None
        with self.assertRaisesRegex(ValueError, 'must be resolved'):
            Microphone(self.input_settings)

    def test_buffer_durations_use_effective_rate(self):
        for rate in (8000, 24000, 44100, 48000):
            self.input_settings.input_sample_rate = rate
            microphone = Microphone(self.input_settings)
            self.assertEqual(microphone._buffer_frames, rate // 10)
            microphone.enable_live_audio()
            self.assertEqual(microphone._buffer_frames, rate // 50)
            self.assertEqual(microphone.stt_chunk_bytes, rate // 10 * 2)

    def test_list_input_devices(self):
        expected = [{'name': 'mic1', 'index': 0, 'max_input_channels': 1}]
        with patch('inputs.microphone.list_audio_devices', return_value=expected):
            self.assertEqual(Microphone.list_input_devices(), expected)

    def test_rejects_more_channels_than_device_supports(self):
        self.input_settings.input_channels = 3
        with self.assertRaisesRegex(ValueError, 'supports 2 channels'):
            Microphone(self.input_settings)

    def test_uses_100ms_input_buffer_for_lower_latency(self):
        self.assertEqual(self.microphone._buffer_frames, 1600)
        self.assertEqual(self.microphone.stt_chunk_bytes, 0)

    def test_enable_live_audio_uses_20ms_chunks_and_100ms_stt_batch_size(self):
        self.microphone.enable_live_audio()
        self.assertEqual(self.microphone._buffer_frames, 320)
        self.assertEqual(self.microphone.stt_chunk_bytes, 3200)

    async def test_uses_low_latency_stream_with_fallback(self):
        import sounddevice

        fallback_stream = MagicMock()
        self.mock_stream_class.side_effect = [sounddevice.PortAudioError('unsupported'), fallback_stream]
        shutdown_event = asyncio.Event()
        await self.microphone._input_queue.put(b'\x01\x00' * 1600)
        stream = self.microphone.get_audio_stream(shutdown_event)
        with self.assertLogs('inputs.microphone', level='WARNING'):
            self.assertEqual(await stream.__anext__(), b'\x01\x00' * 1600)
        self.assertEqual(self.mock_stream_class.call_count, 2)
        self.assertEqual(self.mock_stream_class.call_args_list[0].kwargs['latency'], 'low')
        self.assertNotIn('latency', self.mock_stream_class.call_args_list[1].kwargs)
        for call in self.mock_stream_class.call_args_list:
            self.assertEqual(call.kwargs['samplerate'], 16000)
            self.assertEqual(call.kwargs['device'], 0)
        fallback_stream.start.assert_called_once()
        await stream.aclose()
        self.microphone.stop_audio_stream()

    async def test_live_audio_uses_low_latency_stream_with_fallback(self):
        import sounddevice

        self.microphone.enable_live_audio()
        fallback_stream = MagicMock()
        self.mock_stream_class.side_effect = [sounddevice.PortAudioError('unsupported'), fallback_stream]
        shutdown_event = asyncio.Event()
        await self.microphone._input_queue.put((1.0, b'\x01\x00' * 320))
        stream = self.microphone.get_audio_stream(shutdown_event)
        with (
            patch('inputs.microphone.time.monotonic', return_value=1.02),
            self.assertLogs('inputs.microphone', level='WARNING'),
        ):
            self.assertEqual(await stream.__anext__(), b'\x01\x00' * 320)
        self.assertEqual(self.mock_stream_class.call_count, 2)
        self.assertEqual(self.mock_stream_class.call_args_list[0].kwargs['latency'], 'low')
        self.assertNotIn('latency', self.mock_stream_class.call_args_list[1].kwargs)
        fallback_stream.start.assert_called_once()
        await stream.aclose()
        self.microphone.stop_audio_stream()

    def test_live_capture_retains_latest_chunks_and_logs_overflow(self):
        self.microphone.enable_live_audio()
        maxsize = self.microphone._input_queue.maxsize
        with patch('inputs.microphone.time.monotonic', return_value=1):
            for _ in range(maxsize):
                self.microphone._enqueue_live_audio(0.9, b'\x01\x00' * 320)
            with self.assertLogs('inputs.microphone', level='WARNING'):
                self.microphone._enqueue_live_audio(0.9, b'\x02\x00' * 320)
        self.assertEqual(self.microphone._input_queue.qsize(), maxsize)
        chunks = [self.microphone._input_queue.get_nowait() for _ in range(maxsize)]
        self.assertEqual(chunks[-1][1], b'\x02\x00' * 320)

    async def test_live_capture_rejects_stale_pcm_and_exposes_capture_time(self):
        self.microphone.enable_live_audio()
        self.microphone._input_queue.put_nowait((0.1, b'\x01\x00'))
        self.microphone._input_queue.put_nowait((0.9, b'\x02\x00'))
        stream = self.microphone.get_audio_stream(asyncio.Event())
        with (
            patch('inputs.microphone.time.monotonic', return_value=1),
            self.assertLogs('inputs.microphone', level='WARNING'),
        ):
            self.assertEqual(await stream.__anext__(), b'\x02\x00')
        self.assertEqual(self.microphone.audio_capture_time, 0.9)
        await stream.aclose()
        self.microphone.stop_audio_stream()
