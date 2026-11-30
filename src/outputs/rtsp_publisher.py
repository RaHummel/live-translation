"""Minimal RTSP publisher that pushes an Opus audio stream to a local MediaMTX instance.

Only the small subset of RTSP needed for publishing is implemented:
ANNOUNCE → SETUP (RTP over TCP, interleaved) → RECORD → TEARDOWN.
RTP packets are sent interleaved on the RTSP TCP connection (RFC 2326 §10.12),
so no extra UDP ports are needed between the app and MediaMTX.
"""

import contextlib
import logging
import random
import select
import socket
import struct
import threading

LOGGER = logging.getLogger(__name__)

OPUS_PAYLOAD_TYPE = 111
OPUS_RTP_CLOCK_RATE = 48000  # Opus always uses a 48 kHz RTP clock (RFC 7587)
_USER_AGENT = 'LiveTranslation'


class RtspError(Exception):
    """Raised when the RTSP handshake fails."""


def build_rtp_packet(payload: bytes, sequence: int, timestamp: int, ssrc: int, marker: bool = False) -> bytes:
    """Build an RTP packet (RFC 3550) with a 12 byte fixed header."""
    first_byte = 0x80  # version 2, no padding, no extension, no CSRC
    second_byte = (0x80 if marker else 0x00) | OPUS_PAYLOAD_TYPE
    header = struct.pack(
        '!BBHII', first_byte, second_byte, sequence & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc & 0xFFFFFFFF
    )
    return header + payload


def build_interleaved_frame(channel: int, packet: bytes) -> bytes:
    """Wrap an RTP/RTCP packet for RTSP interleaved TCP transport."""
    return struct.pack('!cBH', b'$', channel, len(packet)) + packet


def build_opus_sdp(path: str) -> str:
    """SDP describing a single Opus audio track."""
    return (
        'v=0\r\n'
        'o=- 0 0 IN IP4 127.0.0.1\r\n'
        f's={path}\r\n'
        'c=IN IP4 0.0.0.0\r\n'
        't=0 0\r\n'
        f'm=audio 0 RTP/AVP {OPUS_PAYLOAD_TYPE}\r\n'
        f'a=rtpmap:{OPUS_PAYLOAD_TYPE} opus/{OPUS_RTP_CLOCK_RATE}/2\r\n'
        f'a=fmtp:{OPUS_PAYLOAD_TYPE} sprop-stereo=0\r\n'
        'a=control:trackID=0\r\n'
    )


class RtspOpusPublisher:
    """Publishes RTP/Opus packets to `rtsp://host:port/path`."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 5.0):
        self._host = host
        self._port = port
        self._path = path
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._cseq = 0
        self._session: str | None = None
        self._send_lock = threading.Lock()
        self._sequence = random.randint(0, 0xFFFF)
        self._ssrc = random.randint(1, 0xFFFFFFFF)

    @property
    def url(self) -> str:
        return f'rtsp://{self._host}:{self._port}/{self._path}'

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        """Perform the RTSP publish handshake. Raises RtspError / OSError on failure."""
        self.close()
        sock = socket.create_connection((self._host, self._port), timeout=self._timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock
        self._cseq = 0
        self._session = None
        try:
            sdp = build_opus_sdp(self._path)
            self._request('ANNOUNCE', self.url, {'Content-Type': 'application/sdp'}, sdp)
            headers = self._request(
                'SETUP',
                f'{self.url}/trackID=0',
                {'Transport': 'RTP/AVP/TCP;unicast;interleaved=0-1;mode=record'},
            )
            session = headers.get('session')
            if not session:
                raise RtspError('RTSP SETUP response did not contain a session id.')
            self._session = session.split(';', 1)[0].strip()
            self._request('RECORD', self.url, {'Range': 'npt=0.000-'})
        except Exception:
            self.close()
            raise
        LOGGER.info('RTSP publisher connected to %s', self.url)

    def send_opus(self, payload: bytes, timestamp: int, marker: bool = False) -> None:
        """Send a single Opus frame as RTP packet. Raises OSError if the connection broke."""
        sock = self._sock
        if sock is None:
            raise ConnectionError('RTSP publisher is not connected.')
        packet = build_rtp_packet(payload, self._sequence, timestamp, self._ssrc, marker)
        self._sequence = (self._sequence + 1) & 0xFFFF
        with self._send_lock:
            sock.sendall(build_interleaved_frame(0, packet))

    def drain_incoming(self) -> None:
        """Read and discard anything the server sent (e.g. RTCP receiver reports) without blocking."""
        sock = self._sock
        if sock is None:
            return
        while True:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return
            data = sock.recv(4096)
            if not data:
                raise ConnectionError('RTSP server closed the connection.')

    def close(self) -> None:
        """Send TEARDOWN (best effort) and close the socket."""
        sock = self._sock
        if sock is None:
            return
        try:
            if self._session is not None:
                with self._send_lock:
                    sock.sendall(self._build_request('TEARDOWN', self.url, {}, ''))
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                sock.close()
            self._sock = None
            self._session = None

    def _build_request(self, method: str, url: str, headers: dict[str, str], body: str) -> bytes:
        self._cseq += 1
        lines = [f'{method} {url} RTSP/1.0', f'CSeq: {self._cseq}', f'User-Agent: {_USER_AGENT}']
        if self._session:
            lines.append(f'Session: {self._session}')
        lines.extend(f'{key}: {value}' for key, value in headers.items())
        body_bytes = body.encode('utf-8')
        if body_bytes:
            lines.append(f'Content-Length: {len(body_bytes)}')
        return ('\r\n'.join(lines) + '\r\n\r\n').encode('utf-8') + body_bytes

    def _request(self, method: str, url: str, headers: dict[str, str], body: str = '') -> dict[str, str]:
        assert self._sock is not None
        self._sock.sendall(self._build_request(method, url, headers, body))
        status, response_headers = self._read_response()
        if status != 200:
            raise RtspError(f'RTSP {method} failed with status {status}.')
        return response_headers

    def _read_response(self) -> tuple[int, dict[str, str]]:
        assert self._sock is not None
        buffer = b''
        while b'\r\n\r\n' not in buffer:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RtspError('RTSP server closed the connection during handshake.')
            buffer += chunk
            if len(buffer) > 65536:
                raise RtspError('RTSP response header too large.')

        head, rest = buffer.split(b'\r\n\r\n', 1)
        lines = head.decode('utf-8', errors='replace').split('\r\n')
        parts = lines[0].split(' ', 2)
        if len(parts) < 2 or not parts[0].startswith('RTSP/'):
            raise RtspError(f'Invalid RTSP response: {lines[0]!r}')
        status = int(parts[1])

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ':' in line:
                key, value = line.split(':', 1)
                headers[key.strip().lower()] = value.strip()

        # Consume (and ignore) a response body, if any.
        remaining = int(headers.get('content-length', '0')) - len(rest)
        while remaining > 0:
            chunk = self._sock.recv(min(remaining, 4096))
            if not chunk:
                break
            remaining -= len(chunk)
        return status, headers
