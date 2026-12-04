import contextlib
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class TranscriptEntry:
    text: str
    timestamp: float
    segment_id: int | None = None


@dataclass(frozen=True)
class PlaybackEntry:
    """The segment whose audio is currently being streamed (``None`` while silent)."""

    segment_id: int | None


HubEntry = TranscriptEntry | PlaybackEntry


class TranscriptHub:
    """Thread-safe fan-out of translated text per language to any number of subscribers.

    Each subscriber gets its own bounded queue, so a slow client can never block the
    translation pipeline (messages to a full queue are dropped). The last few entries per
    language are kept, so clients joining late immediately see recent context. In addition,
    the segment currently being spoken is tracked per language (see :meth:`set_playing`).
    """

    def __init__(self, history_size: int = 20, queue_size: int = 200):
        self._history_size = history_size
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._history: dict[str, deque[TranscriptEntry]] = {}
        self._subscribers: dict[str, set[queue.Queue]] = {}
        self._playing: dict[str, int] = {}

    def publish(self, language: str, text: str, segment_id: int | None = None) -> None:
        text = text.strip()
        if not text:
            return
        entry = TranscriptEntry(text=text, timestamp=time.time(), segment_id=segment_id)
        with self._lock:
            self._history.setdefault(language, deque(maxlen=self._history_size)).append(entry)
            subscribers = list(self._subscribers.get(language, ()))
        self._fan_out(subscribers, entry)

    def set_playing(self, language: str, segment_id: int | None) -> None:
        """Announce the segment whose audio is currently being streamed. Never blocks."""
        with self._lock:
            if segment_id is None:
                self._playing.pop(language, None)
            else:
                self._playing[language] = segment_id
            subscribers = list(self._subscribers.get(language, ()))
        self._fan_out(subscribers, PlaybackEntry(segment_id))

    def subscribe(self, language: str) -> tuple[queue.Queue, list[HubEntry]]:
        """Register a new subscriber. Returns its queue and the current history snapshot
        (followed by the current playback state, if a segment is being spoken)."""
        subscriber: queue.Queue = queue.Queue(maxsize=self._queue_size)
        with self._lock:
            self._subscribers.setdefault(language, set()).add(subscriber)
            history: list[HubEntry] = list(self._history.get(language, ()))
            playing = self._playing.get(language)
        if playing is not None:
            history.append(PlaybackEntry(playing))
        return subscriber, history

    @staticmethod
    def _fan_out(subscribers: list[queue.Queue], entry: HubEntry) -> None:
        for subscriber in subscribers:
            with contextlib.suppress(queue.Full):
                subscriber.put_nowait(entry)

    def unsubscribe(self, language: str, subscriber: queue.Queue) -> None:
        with self._lock:
            subscribers = self._subscribers.get(language)
            if subscribers is not None:
                subscribers.discard(subscriber)
                if not subscribers:
                    del self._subscribers[language]

    def subscriber_count(self, language: str | None = None) -> int:
        with self._lock:
            if language is not None:
                return len(self._subscribers.get(language, ()))
            return sum(len(s) for s in self._subscribers.values())

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
            self._playing.clear()

    def close_all(self) -> None:
        """Wake up all subscribers with a `None` sentinel so they can terminate."""
        with self._lock:
            subscribers = [s for subs in self._subscribers.values() for s in subs]
        for subscriber in subscribers:
            with contextlib.suppress(queue.Full):
                subscriber.put_nowait(None)
