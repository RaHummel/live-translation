"""Built-in web UI server for the WebRTC output.

Serves the listener web page, the list of available language channels, the live
translation text via Server-Sent Events, and proxies WHEP signaling requests to the
local MediaMTX instance. Proxying keeps MediaMTX's HTTP port on localhost and means
listeners only need a single TCP port (plus MediaMTX's UDP media port).

Only the Python standard library is used.
"""

import http.client
import json
import logging
import mimetypes
import queue
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from constants import MEDIAMTX_WEBRTC_PORT, SOURCE_AUDIO_CHANNEL
from servers.webrtc.transcript_hub import HubEntry, PlaybackEntry, TranscriptHub

LOGGER = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / 'static'

_LANG_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
_SESSION_PREFIX = '/whep-session'
_SSE_KEEPALIVE_S = 15.0
_MAX_SDP_BYTES = 64 * 1024
# Explicit types: on Windows `mimetypes` reads the registry, which may map .js to text/plain.
_CONTENT_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.ico': 'image/x-icon',
}


class _WebUIHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, owner: 'WebUIServer'):
        self.owner = owner
        super().__init__(address, handler)


class _RequestHandler(BaseHTTPRequestHandler):
    server: _WebUIHTTPServer
    server_version = 'LiveTranslationWeb/1.0'

    # --- routing ----------------------------------------------------------------

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ('/', '/index.html'):
            self._serve_static('index.html')
        elif path.startswith('/static/'):
            self._serve_static(path[len('/static/') :])
        elif path == '/api/channels':
            self._send_json(self.server.owner.get_channels())
        elif path == '/events':
            self._serve_events()
        else:
            self.send_error(404)

    def do_POST(self):
        path = urlsplit(self.path).path
        match = re.fullmatch(r'/whep/([^/]+)', path)
        if match is None or not _LANG_RE.match(match.group(1)):
            self.send_error(404)
            return
        language = match.group(1)
        if not self.server.owner.has_channel(language):
            self.send_error(404, 'Unknown channel')
            return

        length = self._parse_content_length()
        if length is None or length <= 0 or length > _MAX_SDP_BYTES:
            self.send_error(400, 'Invalid SDP offer')
            return
        offer = self.rfile.read(length)
        self._proxy('POST', f'/{language}/whep', offer, 'application/sdp')

    def do_PATCH(self):
        self._proxy_session('PATCH')

    def do_DELETE(self):
        self._proxy_session('DELETE')

    def log_message(self, format, *args):  # noqa: A002 - signature defined by BaseHTTPRequestHandler
        LOGGER.debug('Web UI %s - %s', self.address_string(), format % args)

    # --- handlers ---------------------------------------------------------------

    def _serve_static(self, name: str):
        static_dir = self.server.owner.static_dir
        try:
            file_path = (static_dir / name).resolve()
            file_path.relative_to(static_dir.resolve())
        except ValueError, OSError:
            self.send_error(404)
            return
        if not file_path.is_file():
            self.send_error(404)
            return

        content = file_path.read_bytes()
        content_type = (
            _CONTENT_TYPES.get(file_path.suffix.lower())
            or mimetypes.guess_type(file_path.name)[0]
            or 'application/octet-stream'
        )
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(content)

    def _send_json(self, payload):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _serve_events(self):
        params = parse_qs(urlsplit(self.path).query)
        language = (params.get('lang') or [''])[0]
        if not _LANG_RE.match(language):
            self.send_error(400, 'Invalid language')
            return

        owner = self.server.owner
        hub = owner.hub
        subscriber, history = hub.subscribe(language)
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('X-Accel-Buffering', 'no')
            self.end_headers()
            self.wfile.write(b'retry: 3000\n\n')
            for entry in history:
                self._write_event(entry)
            self.wfile.flush()

            while not owner.stopping:
                try:
                    entry = subscriber.get(timeout=_SSE_KEEPALIVE_S)
                except queue.Empty:
                    self.wfile.write(b': keepalive\n\n')
                    self.wfile.flush()
                    continue
                if entry is None:
                    break
                self._write_event(entry)
                self.wfile.flush()
        except OSError:
            pass  # client disconnected
        finally:
            hub.unsubscribe(language, subscriber)

    def _write_event(self, entry: HubEntry):
        if isinstance(entry, PlaybackEntry):
            # Named event, so clients that only handle `message` events ignore it.
            self.wfile.write(f'event: playing\ndata: {json.dumps({"id": entry.segment_id})}\n\n'.encode('utf-8'))
            return
        payload = {'text': entry.text, 'ts': entry.timestamp}
        if entry.segment_id is not None:
            payload['id'] = entry.segment_id
        data = json.dumps(payload, ensure_ascii=False)
        self.wfile.write(f'data: {data}\n\n'.encode('utf-8'))

    def _parse_content_length(self) -> int | None:
        raw = self.headers.get('Content-Length')
        if not raw:
            return 0
        try:
            length = int(raw)
        except ValueError:
            return None
        return length if length >= 0 else None

    def _proxy_session(self, method: str):
        path = urlsplit(self.path).path
        if not path.startswith(_SESSION_PREFIX + '/'):
            self.send_error(404)
            return
        upstream_path = path[len(_SESSION_PREFIX) :]
        length = self._parse_content_length()
        if length is None or length > _MAX_SDP_BYTES:
            self.send_error(400)
            return
        body = self.rfile.read(length) if length > 0 else b''
        content_type = self.headers.get('Content-Type', 'application/trickle-ice-sdpfrag')
        self._proxy(method, upstream_path, body, content_type)

    def _proxy(self, method: str, upstream_path: str, body: bytes, content_type: str):
        owner = self.server.owner
        conn = http.client.HTTPConnection('127.0.0.1', owner.whep_port, timeout=10)
        try:
            headers = {'Content-Type': content_type} if body else {}
            conn.request(method, upstream_path, body=body or None, headers=headers)
            response = conn.getresponse()
            data = response.read()
        except OSError as e:
            LOGGER.warning('WHEP proxy %s %s failed: %s', method, upstream_path, e)
            self.send_error(502, 'WebRTC server not reachable')
            return
        finally:
            conn.close()

        self.send_response(response.status)
        upstream_type = response.getheader('Content-Type')
        if upstream_type:
            self.send_header('Content-Type', upstream_type)
        location = response.getheader('Location')
        if location:
            absolute = urljoin(upstream_path, urlsplit(location).path)
            self.send_header('Location', _SESSION_PREFIX + absolute)
            self.send_header('Access-Control-Expose-Headers', 'Location')
        etag = response.getheader('ETag')
        if etag:
            self.send_header('ETag', etag)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)


class WebUIServer:
    """Owns the HTTP server thread for the listener web UI."""

    def __init__(
        self,
        port: int,
        hub: TranscriptHub,
        whep_port: int = MEDIAMTX_WEBRTC_PORT,
        host: str = '0.0.0.0',
        static_dir: Path = STATIC_DIR,
    ):
        self.hub = hub
        self.whep_port = whep_port
        self.static_dir = static_dir
        self.stopping = False
        self._host = host
        self._port = port
        self._channels: list[dict[str, str]] = []
        self._channels_lock = threading.Lock()
        self._httpd: _WebUIHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return self._httpd.server_address[1]
        return self._port

    def is_running(self) -> bool:
        return self._httpd is not None

    def set_channels(self, channels: list[tuple[str, str]]) -> None:
        """Set the available channels as (language_code, display_name) tuples."""
        with self._channels_lock:
            self._channels = [
                {'code': code, 'name': name, **({'kind': 'original'} if code == SOURCE_AUDIO_CHANNEL else {})}
                for code, name in channels
            ]

    def get_channels(self) -> list[dict[str, str]]:
        with self._channels_lock:
            return list(self._channels)

    def has_channel(self, language: str) -> bool:
        with self._channels_lock:
            return any(channel['code'] == language for channel in self._channels)

    def start(self) -> None:
        """Bind the socket and start serving in a daemon thread. Raises OSError if the port is in use."""
        if self._httpd is not None:
            return
        self.stopping = False
        self._httpd = _WebUIHTTPServer((self._host, self._port), _RequestHandler, self)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name='WebUIServer')
        self._thread.start()
        LOGGER.info('Web UI server listening on %s:%d', self._host, self.port)

    def stop(self) -> None:
        if self._httpd is None:
            return
        self.stopping = True
        self.hub.close_all()
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._httpd = None
        self._thread = None
        LOGGER.info('Web UI server stopped.')
