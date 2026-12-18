import asyncio
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import opuslib
from pymumble_py3.constants import PYMUMBLE_CONN_STATE_CONNECTED, PYMUMBLE_SAMPLERATE

from config.config_manager import ConfigManager
from constants import SOURCE_AUDIO_CHANNEL, SOURCE_AUDIO_MAX_BUFFER_S
from controllers.output_server_coordinator import OutputServerCoordinator
from controllers.translation_controller import TranslationController
from core.factory import create_source_output, source_audio_enabled, validate_audio_config
from core.interfaces import LiveSoundOutput, SoundInput, Translator
from core.translation_runner import TranslationRunner
from outputs.mumble import MumbleClient
from outputs.webrtc import WebRTCOutput
from servers.mumble.channel_manager import MumbleChannelManager
from servers.mumble.server_controller import MumbleServerController
from servers.webrtc.server_controller import WebRTCServerController
from utils.language_names import source_audio_name


def source_config(method='webrtc', rate=16000):
    return ConfigManager.create_user_config(
        {
            'input_settings': {'input_sample_rate': rate, 'input_channels': 1},
            'output_settings': {'output_method': method, 'include_source_audio': True},
            'translator_settings': {
                'translator': 'aws',
                'aws_settings': {'source_language': 'de-DE', 'target_languages': {}},
            },
        }
    )


class LiveInput(SoundInput):
    def __init__(self, chunks, hold=False, age=0):
        self.chunks = chunks
        self.hold = hold
        self.age = age
        self.captured_at = None
        self.starts = 0
        self.stopped = 0
        self.live = False

    def enable_live_audio(self):
        self.live = True

    @property
    def audio_capture_time(self):
        return self.captured_at

    async def get_audio_stream(self, shutdown_event):
        self.starts += 1
        for pcm in self.chunks:
            self.captured_at = time.monotonic() - self.age
            yield pcm
            await asyncio.sleep(0)
        if self.hold:
            await shutdown_event.wait()

    def stop_audio_stream(self):
        self.stopped += 1


class LiveOutput(LiveSoundOutput):
    def __init__(self):
        self.chunks = []
        self.budgets = []
        self.stopped = 0

    async def play_live(self, pcm, max_buffer_s):
        self.chunks.append(pcm)
        self.budgets.append(max_buffer_s)

    async def play(self, output_bytes, segment_id=None):
        await self.play_live(output_bytes.read(), 0.5)

    def stop_audio_stream(self):
        self.stopped += 1


class TestSourceAudioConfig(unittest.TestCase):
    def test_option_persists_in_saved_json(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(ConfigManager, 'get_app_config_dir', return_value=Path(directory)),
        ):
            manager = ConfigManager()
            manager.store_config(source_config())
            restored = ConfigManager()
            self.assertTrue(restored.config.output_settings.include_source_audio)

    def test_old_config_defaults_to_enabled(self):
        self.assertTrue(ConfigManager.create_user_config({}).output_settings.include_source_audio)

    def test_invalid_option_is_logged_and_uses_default(self):
        with self.assertLogs('config.config_manager', level='WARNING'):
            config = ConfigManager.create_user_config({'output_settings': {'include_source_audio': 'false'}})
        self.assertTrue(config.output_settings.include_source_audio)

    def test_explicit_disabled_option_is_preserved(self):
        config = ConfigManager.create_user_config({'output_settings': {'include_source_audio': False}})
        self.assertFalse(config.output_settings.include_source_audio)

    def test_default_rate_works_for_both_outputs(self):
        self.assertEqual(PYMUMBLE_SAMPLERATE, 16000)
        for method in ('mumble', 'webrtc'):
            with self.subTest(method=method):
                self.assertTrue(validate_audio_config(source_config(method), []))

    def test_original_with_targets_is_not_original_only(self):
        self.assertFalse(validate_audio_config(source_config(), ['en-US']))

    def test_inactive_for_external_mumble_and_speaker(self):
        for method in ('mumble', 'speaker'):
            config = source_config(method)
            config.output_settings.mumble_settings.use_custom_server = True
            self.assertFalse(source_audio_enabled(config))
            with self.assertRaisesRegex(ValueError, 'Select at least'):
                validate_audio_config(config, [])
            self.assertIsNone(create_source_output(config))

    def test_rejects_wrong_mumble_rate(self):
        with self.assertRaisesRegex(ValueError, '16000 Hz'):
            validate_audio_config(source_config('mumble', 48000), [])

    def test_supported_webrtc_rates_and_invalid_rate(self):
        for rate in (8000, 12000, 16000, 24000, 48000):
            self.assertTrue(validate_audio_config(source_config(rate=rate), []))
        with self.assertRaisesRegex(ValueError, 'WebRTC original audio requires'):
            validate_audio_config(source_config(rate=44100), [])

    @patch('core.factory.WebRTCOutput')
    def test_source_uses_input_rate_without_changing_tts_settings(self, output_cls):
        config = source_config(rate=48000)
        output = create_source_output(config)
        settings, code = output_cls.call_args.args
        self.assertEqual(settings.output_sample_rate, 48000)
        self.assertIsNone(config.output_settings.output_sample_rate)
        self.assertEqual(code, SOURCE_AUDIO_CHANNEL)
        output.connect.assert_called_once()

    @patch('core.factory.MumbleClient')
    def test_source_mumble_has_its_own_mapping(self, output_cls):
        config = source_config('mumble')
        config.output_settings.mumble_settings.language_channel_mapping = {'de-DE': 'German'}
        create_source_output(config)
        settings, code = output_cls.call_args.args
        self.assertEqual(code, SOURCE_AUDIO_CHANNEL)
        self.assertEqual(settings.mumble_settings.language_channel_mapping, {'original': source_audio_name('de-DE')})
        self.assertEqual(config.output_settings.mumble_settings.language_channel_mapping, {'de-DE': 'German'})

    @patch('core.factory.WebRTCOutput')
    def test_failed_source_connection_is_cleaned_up(self, output_cls):
        output_cls.return_value.connect.side_effect = ConnectionError('down')
        with self.assertRaises(ConnectionError):
            create_source_output(source_config())
        output_cls.return_value.stop_audio_stream.assert_called_once()

    def test_original_only_controller_does_not_create_cloud_clients(self):
        controller = TranslationController()
        controller.status_message_signal = MagicMock()
        with (
            patch('core.factory.resolve_input_config', side_effect=lambda config, _: config),
            patch('controllers.translation_controller.create_translator') as translator,
            patch('controllers.translation_controller.create_outputs') as targets,
            patch('controllers.translation_controller.create_source_output', return_value=MagicMock()) as source,
            patch('controllers.translation_controller.Microphone'),
            patch('controllers.translation_controller.TranslationRunner') as runner,
            patch('controllers.translation_controller.threading.Thread'),
        ):
            controller.start_service(source_config())
        translator.assert_not_called()
        targets.assert_not_called()
        source.assert_called_once()
        self.assertIsNone(runner.call_args.args[0])
        self.assertEqual(runner.call_args.args[2], {})
        self.assertIn('Input: 16000 Hz (Manual)', controller.status_message_signal.emit.call_args.args[0])
        self.assertNotIn('TTS Output', controller.status_message_signal.emit.call_args.args[0])

    def test_cli_original_only_never_creates_cloud_clients(self):
        from main import run_cli_mode

        args = MagicMock(source_lang=None, target_lang=None)
        with (
            patch('core.factory.resolve_input_config', side_effect=lambda config, _: config),
            patch('main.create_translator') as translator,
            patch('main.create_outputs') as targets,
            patch('main.Microphone'),
            patch('main.create_source_output'),
            patch('main.TranslationRunner') as runner,
        ):
            runner.return_value.error = None
            run_cli_mode(args, source_config())
        translator.assert_not_called()
        targets.assert_not_called()
        self.assertIsNone(runner.call_args.args[0])


class TestSourceAudioRunner(unittest.IsolatedAsyncioTestCase):
    def test_threaded_original_audio_stops_without_pending_tasks(self):
        started = threading.Event()

        class ThreadInput(LiveInput):
            async def get_audio_stream(self, shutdown_event):
                started.set()
                yield b'\x01\x00' * 1600
                await shutdown_event.wait()

        mic = ThreadInput([])
        source = LiveOutput()
        runner = TranslationRunner(None, mic, {}, source)
        worker = threading.Thread(target=runner.run)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
        finally:
            runner.stop()
            worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(runner.error)
        self.assertEqual((mic.stopped, source.stopped), (1, 1))

    async def test_original_only_captures_once_and_cleans_up(self):
        chunks = [b'\x01\x00' * 1600, b'\x02\x00' * 1600]
        mic = LiveInput(chunks)
        source = LiveOutput()
        runner = TranslationRunner(None, mic, {}, source)
        await runner._run_translation()
        self.assertEqual(source.chunks, chunks)
        self.assertEqual(mic.starts, 1)
        self.assertTrue(mic.live)
        self.assertEqual(mic.stopped, 1)
        self.assertEqual(source.stopped, 1)

    async def test_stt_and_original_receive_identical_chunks(self):
        chunks = [b'\x01\x00' * 1600, b'\x02\x00' * 1600]
        mic = LiveInput(chunks, hold=True)
        source = LiveOutput()
        translator = MagicMock(spec=Translator)
        received = []

        async def translate(outputs, stream, shutdown):
            async for pcm in stream:
                received.append(pcm)
                if len(received) == len(chunks):
                    await asyncio.sleep(0)
                    shutdown.set()
                    return

        translator.start_translation = translate
        runner = TranslationRunner(translator, mic, {}, source)
        await asyncio.wait_for(runner._run_translation(), 1)
        self.assertEqual(received, chunks)
        self.assertEqual(source.chunks, chunks)
        self.assertEqual(mic.starts, 1)

    async def test_slow_provider_does_not_block_original(self):
        chunks = [b'\x01\x00' * 1600] * 110
        mic = LiveInput(chunks, hold=True)
        source = LiveOutput()
        translator = MagicMock(spec=Translator)
        translator.start_translation = AsyncMock(side_effect=lambda *_args: None)

        async def blocked(*_args):
            await asyncio.Event().wait()

        translator.start_translation = blocked
        runner = TranslationRunner(translator, mic, {}, source)
        task = asyncio.create_task(runner._run_translation())
        with self.assertLogs('core.translation_runner', level='WARNING'):
            for _ in range(300):
                if len(source.chunks) == len(chunks):
                    break
                await asyncio.sleep(0)
            runner._shutdown_event.set()
            await asyncio.wait_for(task, 1)
        self.assertEqual(source.chunks, chunks)
        self.assertEqual(source.stopped, 1)

    async def test_capture_age_is_subtracted_from_sender_budget(self):
        source = LiveOutput()
        mic = LiveInput([b'\x01\x00' * 320], age=0.05)
        await TranslationRunner(None, mic, {}, source)._run_translation()
        self.assertGreater(source.budgets[0], 0)
        self.assertLessEqual(source.budgets[0] + 0.05, SOURCE_AUDIO_MAX_BUFFER_S)

    async def test_stt_batches_small_live_chunks_while_original_receives_each_chunk(self):
        small_chunks = [bytes([i + 1, 0]) * 320 for i in range(6)]

        class BatchedLiveInput(LiveInput):
            @property
            def stt_chunk_bytes(self):
                return 3200

        mic = BatchedLiveInput(small_chunks)
        source = LiveOutput()
        translator = MagicMock(spec=Translator)
        received = []

        async def translate(_outputs, stream, _shutdown):
            async for pcm in stream:
                received.append(pcm)

        translator.start_translation = translate
        await asyncio.wait_for(TranslationRunner(translator, mic, {}, source)._run_translation(), 1)
        self.assertEqual(source.chunks, small_chunks)
        self.assertEqual(received, [b''.join(small_chunks[:5]), small_chunks[5]])

    async def test_stale_audio_is_dropped_and_logged(self):
        source = LiveOutput()
        with self.assertLogs('core.translation_runner', level='WARNING'):
            await TranslationRunner(None, LiveInput([b'\x01\x00'], age=0.6), {}, source)._run_translation()
        self.assertEqual(source.chunks, [])

    async def test_playback_failure_cancels_capture_and_cleans_outputs(self):
        source = LiveOutput()
        source.play_live = AsyncMock(side_effect=ConnectionError('disconnected'))
        mic = LiveInput([b'\x01\x00'], hold=True)
        target = LiveOutput()
        runner = TranslationRunner(None, mic, {'en': target}, source)
        with self.assertRaisesRegex(ConnectionError, 'disconnected'):
            await asyncio.wait_for(runner._run_translation(), 1)
        self.assertEqual((mic.stopped, target.stopped, source.stopped), (1, 1, 1))
        self.assertFalse([task for task in asyncio.all_tasks() if task.get_name().startswith('OriginalAudio')])

    async def test_cleanup_failure_still_closes_other_outputs(self):
        mic = LiveInput([])
        mic.stop_audio_stream = MagicMock(side_effect=OSError('device disconnected'))
        source = LiveOutput()
        target = LiveOutput()
        with self.assertRaises(ExceptionGroup):
            await TranslationRunner(None, mic, {'en': target}, source)._run_translation()
        self.assertEqual((source.stopped, target.stopped), (1, 1))


class TestSourceAudioServers(unittest.TestCase):
    def test_mumble_original_only_channel_and_removal(self):
        manager = MumbleChannelManager('localhost', 64738, 'test')
        manager._mumble = MagicMock()
        manager._mumble.connected = PYMUMBLE_CONN_STATE_CONNECTED
        manager._mumble.channels.get_childs.return_value = [{'name': 'German', 'channel_id': 1}]
        with patch.object(manager, '_wait_for_channel', return_value=True):
            manager.sync_channels(set(), source_audio_name('de-DE'))
        manager._mumble.channels.new_channel.assert_called_once_with(0, source_audio_name('de-DE'), temporary=False)
        manager._mumble.channels.remove_channel.assert_called_once_with(1)

    def test_mumble_cleanup_does_not_delete_synchronized_channels(self):
        controller = MumbleServerController(Path('/unused'))
        manager = MagicMock()
        controller._needs_channel_cleanup = True
        controller._sync_channels(manager, {'de-DE'}, source_audio_name('de-DE'))
        controller._clear_channels_if_needed(manager)
        manager.remove_all_channels.assert_called_once()
        manager.sync_channels.assert_called_once_with({'de-DE'}, source_audio_name('de-DE'))

    def test_webrtc_channel_survives_target_updates_and_changes_label(self):
        controller = WebRTCServerController(Path('/unused'))
        controller._web_server = MagicMock()
        controller.set_channels({'de-DE'}, 'de-DE')
        self.assertEqual(controller._channels[-1], ('original', source_audio_name('de-DE')))
        self.assertEqual(len(controller._channels), 2)
        controller.set_channels(set(), 'en-US')
        self.assertEqual(controller._channels, [('original', source_audio_name('en-US'))])
        controller.set_channels(set())
        self.assertEqual(controller._channels, [])

    def test_coordinator_creates_source_channel_before_starting_audio(self):
        mumble = MumbleServerController(Path('/unused'))
        webrtc = WebRTCServerController(Path('/unused'))
        manager = MagicMock()
        config = source_config('mumble', rate=None)
        coordinator = OutputServerCoordinator(manager, mumble, webrtc)
        callback = MagicMock()
        with (
            patch.object(mumble, 'is_installed', return_value=True),
            patch.object(mumble, 'is_running', return_value=True),
            patch.object(mumble, 'sync_channels', side_effect=lambda *_args: mumble.channels_synced.emit()) as sync,
        ):
            coordinator.start_translation(config, set(), callback)
        sync.assert_called_once_with(set(), source_audio_name('de-DE'))
        callback.assert_called_once_with(config, None)

    def test_pending_coordinator_callback_is_cancelled(self):
        mumble = MumbleServerController(Path('/unused'))
        webrtc = WebRTCServerController(Path('/unused'))
        coordinator = OutputServerCoordinator(MagicMock(), mumble, webrtc)
        callback = MagicMock()
        with (
            patch.object(webrtc, 'is_installed', return_value=True),
            patch.object(webrtc, 'start'),
        ):
            coordinator.start_translation(source_config(), set(), callback)
        coordinator.cancel_start()
        webrtc.server_started.emit()
        callback.assert_not_called()

    def test_webrtc_source_buffer_keeps_recent_pcm_within_total_budget(self):
        output = WebRTCOutput(
            replace(source_config().output_settings, output_sample_rate=16000), 'original', publisher=MagicMock()
        )
        old = b'\x01\x00' * 3200
        new = b'\x02\x00' * 3200
        with self.assertLogs('outputs.webrtc', level='WARNING'):
            asyncio.run(output.play_live(old, 0.3))
            asyncio.run(output.play_live(new, 0.3))
        self.assertLessEqual(output.buffered_seconds() + 0.2, 0.5)
        self.assertTrue(output._buffer.endswith(new))
        output.stop_audio_stream()

    def test_webrtc_stale_sender_buffer_is_not_sent_after_reconnect(self):
        output = WebRTCOutput(
            replace(source_config().output_settings, output_sample_rate=16000), 'original', publisher=MagicMock()
        )
        asyncio.run(output.play_live(b'\x01\x00' * 1600, 0.1))
        with (
            patch('outputs.webrtc.time.monotonic', return_value=output._live_chunks[0][0] + 1),
            self.assertLogs('outputs.webrtc', level='WARNING'),
        ):
            self.assertIsNone(output._next_frame())
        output.stop_audio_stream()

    def test_new_live_pcm_does_not_extend_the_deadline_of_old_audio(self):
        output = WebRTCOutput(
            replace(source_config().output_settings, output_sample_rate=16000), 'original', publisher=MagicMock()
        )
        with patch('outputs.webrtc.time.monotonic', return_value=0):
            asyncio.run(output.play_live(b'\x01\x00' * 320, 0.3))
        with patch('outputs.webrtc.time.monotonic', return_value=0.2):
            asyncio.run(output.play_live(b'\x02\x00' * 320, 0.3))
        with (
            patch('outputs.webrtc.time.monotonic', return_value=0.4),
            self.assertLogs('outputs.webrtc', level='WARNING'),
        ):
            self.assertEqual(output._next_frame(), b'\x02\x00' * 320)
        self.assertEqual(output.buffered_seconds(), 0)
        output.stop_audio_stream()

    def test_original_pcm_encodes_valid_opus_at_all_supported_rates(self):
        for rate in (8000, 12000, 16000, 24000, 48000):
            with self.subTest(rate=rate):
                publisher = MagicMock()
                settings = replace(source_config().output_settings, output_sample_rate=rate)
                output = WebRTCOutput(settings, 'original', publisher=publisher)
                samples = rate // 50
                asyncio.run(output.play_live(b'\x10\x00' * samples, 0.4))
                self.assertTrue(output._send_frame(False))
                encoded, timestamp = publisher.send_opus.call_args.args
                decoded = opuslib.Decoder(rate, 1).decode(encoded, samples)
                self.assertEqual(len(decoded), samples * 2)
                self.assertEqual(timestamp, 0)
                self.assertEqual(output._timestamp, 960)
                output.stop_audio_stream()

    def test_reconnect_completed_after_stop_cannot_send_original_audio(self):
        publisher = MagicMock()
        publisher.connected = False
        output = WebRTCOutput(
            replace(source_config().output_settings, output_sample_rate=16000), 'original', publisher=publisher
        )
        publisher.connect.side_effect = output._stop_event.set
        output._run()
        publisher.send_opus.assert_not_called()
        publisher.close.assert_called_once()

    @patch('outputs.mumble.Mumble')
    def test_mumble_source_clears_old_backlog_without_changing_pcm(self, mumble_cls):
        settings = replace(source_config('mumble').output_settings, output_sample_rate=PYMUMBLE_SAMPLERATE)
        settings.mumble_settings.language_channel_mapping = {'original': source_audio_name('de-DE')}
        output = MumbleClient(settings, 'original')
        mumble_cls.return_value.connected = PYMUMBLE_CONN_STATE_CONNECTED
        sender = mumble_cls.return_value.sound_output
        sender.get_buffer_size.return_value = 0.4
        pcm = b'\x01\x00' * 1600
        with self.assertLogs('outputs.mumble', level='WARNING'):
            asyncio.run(output.play_live(pcm, 0.3))
        sender.clear_buffer.assert_called_once()
        sender.add_sound.assert_called_once_with(pcm)
