import socket
import struct
import threading
import unittest

from sound_outputs.rtsp_publisher import (
    OPUS_PAYLOAD_TYPE,
    RtspError,
    RtspOpusPublisher,
    build_interleaved_frame,
    build_opus_sdp,
    build_rtp_packet,
)


class FakeRtspServer:
    """Accepts one connection, answers ANNOUNCE/SETUP/RECORD and collects interleaved frames."""

    def __init__(self, fail_method: str | None = None):
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(('127.0.0.1', 0))
        self._listener.listen(1)
        self.port = self._listener.getsockname()[1]
        self.fail_method = fail_method
        self.requests: list[tuple[str, dict[str, str], str]] = []
        self.frames: list[tuple[int, bytes]] = []
        self.done = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._listener.close()
        self._thread.join(timeout=2)

    def _serve(self):
        try:
            conn, _ = self._listener.accept()
        except OSError:
            return
        buffer = b''
        with conn:
            while True:
                try:
                    chunk = conn.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                buffer = self._process(conn, buffer)
        self.done.set()

    def _process(self, conn, buffer: bytes) -> bytes:
        while buffer:
            if buffer[:1] == b'$':
                if len(buffer) < 4:
                    return buffer
                channel, length = struct.unpack('!BH', buffer[1:4])
                if len(buffer) < 4 + length:
                    return buffer
                self.frames.append((channel, buffer[4 : 4 + length]))
                buffer = buffer[4 + length :]
                continue
            if b'\r\n\r\n' not in buffer:
                return buffer
            head, rest = buffer.split(b'\r\n\r\n', 1)
            lines = head.decode().split('\r\n')
            method = lines[0].split(' ')[0]
            headers = {k.strip().lower(): v.strip() for k, v in (line.split(':', 1) for line in lines[1:])}
            length = int(headers.get('content-length', '0'))
            if len(rest) < length:
                return buffer
            body, buffer = rest[:length].decode(), rest[length:]
            self.requests.append((method, headers, body))
            if method == 'TEARDOWN':
                continue
            status = '400 Bad Request' if method == self.fail_method else '200 OK'
            extra = 'Session: 12345678;timeout=60\r\n' if method == 'SETUP' else ''
            conn.sendall(f'RTSP/1.0 {status}\r\nCSeq: {headers["cseq"]}\r\n{extra}\r\n'.encode())
        return buffer


class TestRtpHelpers(unittest.TestCase):
    def test_build_rtp_packet_header(self):
        packet = build_rtp_packet(b'abc', sequence=0x1_0001, timestamp=960, ssrc=0xDEADBEEF, marker=True)
        first, second, seq, ts, ssrc = struct.unpack('!BBHII', packet[:12])
        self.assertEqual(first, 0x80)
        self.assertEqual(second, 0x80 | OPUS_PAYLOAD_TYPE)
        self.assertEqual(seq, 1)  # wraps at 16 bit
        self.assertEqual(ts, 960)
        self.assertEqual(ssrc, 0xDEADBEEF)
        self.assertEqual(packet[12:], b'abc')

    def test_build_rtp_packet_without_marker(self):
        packet = build_rtp_packet(b'', 1, 0, 1)
        self.assertEqual(packet[1], OPUS_PAYLOAD_TYPE)

    def test_interleaved_frame(self):
        frame = build_interleaved_frame(0, b'12345')
        self.assertEqual(frame[:4], b'$\x00\x00\x05')
        self.assertEqual(frame[4:], b'12345')

    def test_sdp_contains_opus(self):
        sdp = build_opus_sdp('de-DE')
        self.assertIn('a=rtpmap:111 opus/48000/2', sdp)
        self.assertIn('a=control:trackID=0', sdp)


class TestRtspOpusPublisher(unittest.TestCase):
    def test_handshake_and_send(self):
        server = FakeRtspServer()
        publisher = RtspOpusPublisher('127.0.0.1', server.port, 'de-DE')
        try:
            publisher.connect()
            self.assertTrue(publisher.connected)
            publisher.send_opus(b'\x01\x02', timestamp=0, marker=True)
            publisher.send_opus(b'\x03', timestamp=960)
            publisher.drain_incoming()
        finally:
            publisher.close()
        server.done.wait(2)
        server.close()

        methods = [method for method, _, _ in server.requests]
        self.assertEqual(methods, ['ANNOUNCE', 'SETUP', 'RECORD', 'TEARDOWN'])
        self.assertIn('opus/48000', server.requests[0][2])
        self.assertIn('interleaved=0-1', server.requests[1][1]['transport'])
        self.assertEqual(server.requests[2][1]['session'], '12345678')

        self.assertEqual(len(server.frames), 2)
        channel, packet = server.frames[0]
        self.assertEqual(channel, 0)
        self.assertEqual(packet[12:], b'\x01\x02')
        self.assertTrue(packet[1] & 0x80)
        seq1 = struct.unpack('!H', server.frames[0][1][2:4])[0]
        seq2 = struct.unpack('!H', server.frames[1][1][2:4])[0]
        self.assertEqual((seq1 + 1) & 0xFFFF, seq2)
        self.assertFalse(publisher.connected)

    def test_failed_handshake_raises(self):
        server = FakeRtspServer(fail_method='ANNOUNCE')
        publisher = RtspOpusPublisher('127.0.0.1', server.port, 'de-DE')
        with self.assertRaises(RtspError):
            publisher.connect()
        self.assertFalse(publisher.connected)
        server.close()

    def test_connection_refused(self):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        publisher = RtspOpusPublisher('127.0.0.1', port, 'de-DE', timeout=1)
        with self.assertRaises(OSError):
            publisher.connect()

    def test_send_without_connection_raises(self):
        publisher = RtspOpusPublisher('127.0.0.1', 1, 'de-DE')
        with self.assertRaises(ConnectionError):
            publisher.send_opus(b'x', 0)


if __name__ == '__main__':
    unittest.main()
