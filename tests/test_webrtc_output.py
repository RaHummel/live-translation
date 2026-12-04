import asyncio
import io
import unittest
from unittest.mock import MagicMock

from config.model.config_models import MumbleSettings, OutputSettings, SpeakerSettings
from outputs.webrtc import WebRTCOutput


def _settings(sample_rate: int = 16000) -> OutputSettings:
    return OutputSettings('webrtc', sample_rate, 1024, SpeakerSettings('spk', 0), MumbleSettings('localhost', 1, {}))


class TestWebRTCOutput(unittest.TestCase):
    def setUp(self):
        self.publisher = MagicMock()
        self.publisher.connected = True
        self.output = WebRTCOutput(_settings(), 'de-DE', publisher=self.publisher)

    def tearDown(self):
        self.output.stop_audio_stream()

    def test_play_queues_pcm(self):
        asyncio.run(self.output.play(io.BytesIO(b'\x01\x00' * 16000)))
        self.assertAlmostEqual(self.output.buffered_seconds(), 1.0)

    def test_play_drops_odd_byte(self):
        asyncio.run(self.output.play(io.BytesIO(b'\x01\x00\x02')))
        self.assertAlmostEqual(self.output.buffered_seconds(), 1 / 16000)

    def test_send_frame_with_speech_sets_marker_once(self):
        asyncio.run(self.output.play(io.BytesIO(b'\x10\x00' * 640)))  # two 20 ms frames

        self.assertTrue(self.output._send_frame(was_speaking=False))
        self.assertTrue(self.output._send_frame(was_speaking=True))
        self.assertFalse(self.output._send_frame(was_speaking=True))

        calls = self.publisher.send_opus.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0].kwargs['marker'])
        self.assertFalse(calls[1].kwargs['marker'])
        self.assertFalse(calls[2].kwargs['marker'])
        timestamps = [call.args[1] for call in calls]
        self.assertEqual(timestamps, [0, 960, 1920])

    def test_partial_frame_is_padded(self):
        asyncio.run(self.output.play(io.BytesIO(b'\x10\x00' * 100)))
        frame = self.output._next_frame()
        assert frame is not None
        self.assertEqual(len(frame), 640)
        self.assertIsNone(self.output._next_frame())

    def test_playback_callback_reports_segment_changes(self):
        events = []
        output = WebRTCOutput(
            _settings(), 'de-DE', publisher=self.publisher, on_playback=lambda lang, seg: events.append((lang, seg))
        )
        asyncio.run(output.play(io.BytesIO(b'\x10\x00' * 640), segment_id=1))  # two frames
        asyncio.run(output.play(io.BytesIO(b'\x10\x00' * 480), segment_id=2))  # 1.5 frames

        was_speaking = False
        for _ in range(5):
            was_speaking = output._send_frame(was_speaking)

        # Segment 2 starts in the third frame, the fourth frame is its padded rest, then silence.
        self.assertEqual(events, [('de-DE', 1), ('de-DE', 2), ('de-DE', None)])

    def test_playback_callback_skips_discarded_segments_and_reports_stop(self):
        events = []
        output = WebRTCOutput(
            _settings(), 'de-DE', publisher=self.publisher, on_playback=lambda lang, seg: events.append(seg)
        )
        asyncio.run(output.play(io.BytesIO(b'\x10\x00' * 320), segment_id=1))
        with output._buffer_lock:
            output._discard_buffer_bytes(640)
        asyncio.run(output.play(io.BytesIO(b'\x10\x00' * 320), segment_id=2))
        output._send_frame(False)
        output.stop_audio_stream()

        self.assertEqual(events, [2, None])

    def test_playback_callback_errors_do_not_break_sending(self):
        callback = MagicMock(side_effect=RuntimeError('boom'))
        output = WebRTCOutput(_settings(), 'de-DE', publisher=self.publisher, on_playback=callback)
        asyncio.run(output.play(io.BytesIO(b'\x10\x00' * 320), segment_id=7))

        self.assertTrue(output._send_frame(False))
        callback.assert_called_once_with('de-DE', 7)

    def test_8khz_frame_size(self):
        output = WebRTCOutput(_settings(8000), 'en-US', publisher=self.publisher)
        self.assertEqual(output._frame_bytes, 320)
        self.assertEqual(output._timestamp_step, 960)

    def test_connect_failure_raises_connection_error(self):
        self.publisher.connect.side_effect = OSError('refused')
        with self.assertRaises(ConnectionError):
            self.output.connect()

    def test_connect_starts_sender_and_stop_closes(self):
        self.output.connect()
        self.assertIsNotNone(self.output._thread)
        self.output.stop_audio_stream()
        self.assertIsNone(self.output._thread)
        self.publisher.close.assert_called()


if __name__ == '__main__':
    unittest.main()
