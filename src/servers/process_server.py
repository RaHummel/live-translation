"""Shared building blocks for controllers that manage a local server process (Mumble, MediaMTX).

Both servers follow the same lifecycle:
  1. A worker starts the process in a background ``QThread`` and polls until it's ready.
  2. The controller takes over the ``Popen`` handle and reports ``server_started``.
  3. On stop, the process is terminated (and killed if it doesn't exit in time).
"""

import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

LOGGER = logging.getLogger(__name__)

_TERMINATE_TIMEOUT_S = 5


class ProcessStartWorker(QObject):
    """Base worker (runs in a QThread) that launches a process and waits until it is ready.

    Subclasses implement ``run()`` and typically call ``_launch_and_wait()``.
    """

    started = Signal()
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.process: subprocess.Popen | None = None

    def run(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def _launch_and_wait(
        self,
        args: list[str],
        is_ready: Callable[[], bool],
        *,
        name: str,
        timeout_s: float,
        poll_interval_s: float = 0.2,
        exit_hint: str = '',
        **popen_kwargs,
    ) -> None:
        """Starts *args* and blocks until *is_ready* returns True.

        Raises:
            RuntimeError: If the process exits early or doesn't become ready within *timeout_s*.
        """
        LOGGER.info('Starting %s: %s', name, args)
        self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **popen_kwargs)

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f'{name} exited unexpectedly (returncode={self.process.returncode}).{exit_hint}')
            if is_ready():
                LOGGER.info('%s is ready.', name)
                return
            time.sleep(poll_interval_s)

        self._kill()
        raise RuntimeError(f'{name} did not become ready within {timeout_s}s.')

    def _kill(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()


class ProcessServerController(QObject):
    """Base class for controllers managing the lifecycle of one local server process.

    Signals:
        server_started (): Emitted when the server is ready to accept connections.
        server_stopped (): Emitted when the server has been stopped.
        server_error (str): Emitted when starting the server fails.
        status_changed (str): Human-readable status update.
    """

    server_started = Signal()
    server_stopped = Signal()
    server_error = Signal(str)
    status_changed = Signal(str)

    #: Human-readable server name used in log and status messages.
    server_name = 'Server'

    def __init__(self, install_dir: Path, parent=None):
        super().__init__(parent)
        self._install_dir = install_dir
        self._process: subprocess.Popen | None = None
        self._start_thread: QThread | None = None
        self._start_worker: ProcessStartWorker | None = None

    def is_running(self) -> bool:
        """Returns True if the server process is alive."""
        return self._process is not None and self._process.poll() is None

    def _is_starting(self) -> bool:
        return self._start_thread is not None

    def _start_worker_thread(self, worker: ProcessStartWorker) -> None:
        """Runs *worker* in a new QThread and wires its result to ``_on_worker_started``/``_on_worker_error``."""
        thread = QThread(self)
        worker.moveToThread(thread)
        self._start_thread = thread
        self._start_worker = worker

        thread.started.connect(worker.run)
        worker.started.connect(self._on_worker_started)
        worker.error.connect(self._on_worker_error)
        worker.started.connect(thread.quit)
        worker.error.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_worker_started(self) -> None:
        # Take over the Popen handle before the worker thread is cleaned up.
        if self._start_worker is not None:
            self._process = self._start_worker.process
        self._start_thread = None
        self._start_worker = None
        self.status_changed.emit(f'{self.server_name} running.')
        self.server_started.emit()
        self._on_server_ready()

    def _on_worker_error(self, msg: str) -> None:
        self._start_thread = None
        self._start_worker = None
        self._process = None
        self._on_start_failed()
        self._fail(msg)

    def _on_server_ready(self) -> None:
        """Hook: called after ``server_started`` has been emitted."""

    def _on_start_failed(self) -> None:
        """Hook: clean up additional resources when the start failed."""

    def _fail(self, msg: str) -> None:
        LOGGER.error(msg)
        self.status_changed.emit(f'{self.server_name} error: {msg}')
        self.server_error.emit(msg)

    def _terminate_process(self) -> None:
        """Terminates the server process (kills it if it doesn't exit in time)."""
        process = self._process
        self._process = None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=_TERMINATE_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                LOGGER.warning('%s did not terminate within %ss, killing.', self.server_name, _TERMINATE_TIMEOUT_S)
                process.kill()
        except Exception as e:
            LOGGER.error('Error stopping %s: %s', self.server_name, e)
