import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from servers.webrtc.transcript_hub import PlaybackEntry, TranscriptHub
from servers.webrtc.web_server import WebUIServer


class TestTranscriptHub(unittest.TestCase):
    def test_publish_reaches_subscribers_of_language_only(self):
        hub = TranscriptHub()
        de_queue, _ = hub.subscribe('de-DE')
        en_queue, _ = hub.subscribe('en-US')

        hub.publish('de-DE', ' Hallo Welt ')

        self.assertEqual(de_queue.get_nowait().text, 'Hallo Welt')
        self.assertTrue(en_queue.empty())

    def test_history_is_returned_on_subscribe_and_bounded(self):
        hub = TranscriptHub(history_size=2)
        for text in ('a', 'b', 'c'):
            hub.publish('de-DE', text)
        _, history = hub.subscribe('de-DE')
        self.assertEqual([entry.text for entry in history], ['b', 'c'])

    def test_empty_text_is_ignored(self):
        hub = TranscriptHub()
        hub.publish('de-DE', '   ')
        _, history = hub.subscribe('de-DE')
        self.assertEqual(history, [])

    def test_full_queue_does_not_block(self):
        hub = TranscriptHub(queue_size=1)
        subscriber, _ = hub.subscribe('de-DE')
        hub.publish('de-DE', 'one')
        hub.publish('de-DE', 'two')  # dropped, must not raise
        self.assertEqual(subscriber.get_nowait().text, 'one')

    def test_playing_state_is_broadcast_and_sent_to_late_subscribers(self):
        hub = TranscriptHub()
        early, _ = hub.subscribe('de-DE')
        hub.publish('de-DE', 'Hallo', 5)
        hub.set_playing('de-DE', 5)

        self.assertEqual(early.get_nowait().segment_id, 5)
        self.assertEqual(early.get_nowait(), PlaybackEntry(5))
        _, history = hub.subscribe('de-DE')
        self.assertEqual(history[-1], PlaybackEntry(5))

        hub.set_playing('de-DE', None)
        self.assertEqual(early.get_nowait(), PlaybackEntry(None))
        _, history = hub.subscribe('de-DE')
        self.assertEqual([entry.text for entry in history], ['Hallo'])

    def test_clear_history_resets_playing_state(self):
        hub = TranscriptHub()
        hub.set_playing('de-DE', 1)
        hub.clear_history()
        _, history = hub.subscribe('de-DE')
        self.assertEqual(history, [])

    def test_unsubscribe_and_close_all(self):
        hub = TranscriptHub()
        subscriber, _ = hub.subscribe('de-DE')
        self.assertEqual(hub.subscriber_count('de-DE'), 1)
        hub.close_all()
        self.assertIsNone(subscriber.get_nowait())
        hub.unsubscribe('de-DE', subscriber)
        self.assertEqual(hub.subscriber_count(), 0)


class _FakeWhepHandler(BaseHTTPRequestHandler):
    received: list[tuple[str, str, bytes]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.received.append(('POST', self.path, body))
        if self.path.startswith('/offline/'):
            self.send_response(404)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        answer = b'v=0\r\nanswer'
        self.send_response(201)
        self.send_header('Content-Type', 'application/sdp')
        self.send_header('Location', 'whep/session-1')
        self.send_header('Content-Length', str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def do_DELETE(self):
        self.received.append(('DELETE', self.path, b''))
        self.send_response(200)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, format, *args):  # noqa: A002
        pass


class TestWebUIServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = HTTPServer(('127.0.0.1', 0), _FakeWhepHandler)
        cls.upstream_thread = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.upstream_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.upstream.shutdown()
        cls.upstream.server_close()

    def setUp(self):
        _FakeWhepHandler.received = []
        self.hub = TranscriptHub()
        self.server = WebUIServer(0, self.hub, whep_port=self.upstream.server_address[1], host='127.0.0.1')
        self.server.set_channels([('de-DE', 'German'), ('en-US', 'English'), ('offline', 'Offline')])
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def _request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response, data

    def test_index_is_served(self):
        response, data = self._request('GET', '/')
        self.assertEqual(response.status, 200)
        self.assertIn('text/html', response.getheader('Content-Type'))
        self.assertIn(b'Live Translation', data)

    def test_static_js_has_js_content_type(self):
        response, _ = self._request('GET', '/static/app.js')
        self.assertEqual(response.status, 200)
        self.assertIn('javascript', response.getheader('Content-Type'))

    def test_path_traversal_is_blocked(self):
        response, _ = self._request('GET', '/static/../web_server.py')
        self.assertEqual(response.status, 404)

    def test_channels_api(self):
        response, data = self._request('GET', '/api/channels')
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(data)[0], {'code': 'de-DE', 'name': 'German'})

    def test_original_audio_channel_api_and_whep(self):
        self.server.set_channels([('original', 'Original audio - German')])
        response, data = self._request('GET', '/api/channels')
        self.assertEqual(response.status, 200)
        self.assertEqual(
            json.loads(data), [{'code': 'original', 'name': 'Original audio - German', 'kind': 'original'}]
        )
        response, _ = self._request(
            'POST', '/whep/original', body=b'v=0\r\noffer', headers={'Content-Type': 'application/sdp'}
        )
        self.assertEqual(response.status, 201)
        self.assertEqual(_FakeWhepHandler.received[-1][1], '/original/whep')

    def test_whep_offer_is_proxied_and_location_rewritten(self):
        response, data = self._request(
            'POST', '/whep/de-DE', body=b'v=0\r\noffer', headers={'Content-Type': 'application/sdp'}
        )
        self.assertEqual(response.status, 201)
        self.assertEqual(data, b'v=0\r\nanswer')
        self.assertEqual(response.getheader('Location'), '/whep-session/de-DE/whep/session-1')
        self.assertEqual(_FakeWhepHandler.received[0], ('POST', '/de-DE/whep', b'v=0\r\noffer'))

        response, _ = self._request('DELETE', '/whep-session/de-DE/whep/session-1')
        self.assertEqual(response.status, 200)
        self.assertEqual(_FakeWhepHandler.received[1][:2], ('DELETE', '/de-DE/whep/session-1'))

    def test_whep_not_live_returns_404(self):
        response, _ = self._request('POST', '/whep/offline', body=b'v=0', headers={'Content-Type': 'application/sdp'})
        self.assertEqual(response.status, 404)

    def test_whep_unknown_channel_is_rejected(self):
        response, _ = self._request('POST', '/whep/fr-FR', body=b'v=0', headers={'Content-Type': 'application/sdp'})
        self.assertEqual(response.status, 404)
        self.assertEqual(_FakeWhepHandler.received, [])

    def test_sse_delivers_history_and_live_text(self):
        self.hub.publish('de-DE', 'Erster Satz')
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        conn.request('GET', '/events?lang=de-DE')
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn('text/event-stream', response.getheader('Content-Type'))

        def read_event():
            while True:
                line = response.fp.readline().decode()
                if line.startswith('data: '):
                    return json.loads(line[len('data: ') :])['text']

        self.assertEqual(read_event(), 'Erster Satz')
        self.hub.publish('de-DE', 'Zweiter Satz')
        self.assertEqual(read_event(), 'Zweiter Satz')
        conn.close()

    def test_sse_sends_segment_ids_and_playing_events(self):
        self.hub.publish('de-DE', 'Erster Satz', 3)
        self.hub.set_playing('de-DE', 3)
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        conn.request('GET', '/events?lang=de-DE')
        response = conn.getresponse()

        def read_event():
            event = 'message'
            while True:
                line = response.fp.readline().decode()
                if line.startswith('event: '):
                    event = line[len('event: ') :].strip()
                elif line.startswith('data: '):
                    return event, json.loads(line[len('data: ') :])

        event, data = read_event()
        self.assertEqual((event, data['text'], data['id']), ('message', 'Erster Satz', 3))
        self.assertEqual(read_event(), ('playing', {'id': 3}))
        self.hub.set_playing('de-DE', None)
        self.assertEqual(read_event(), ('playing', {'id': None}))
        conn.close()

    def test_sse_rejects_invalid_language(self):
        response, _ = self._request('GET', '/events?lang=../etc')
        self.assertEqual(response.status, 400)

    def test_invalid_content_length_returns_400(self):
        response, _ = self._request(
            'POST', '/whep/de-DE', body=b'v=0', headers={'Content-Type': 'application/sdp', 'Content-Length': 'abc'}
        )
        self.assertEqual(response.status, 400)

        response, _ = self._request(
            'PATCH',
            '/whep-session/de-DE/whep/session-1',
            body=b'ice',
            headers={'Content-Type': 'application/trickle-ice-sdpfrag', 'Content-Length': 'invalid'},
        )
        self.assertEqual(response.status, 400)
