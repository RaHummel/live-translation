import errno
import logging
import re
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Signal

from constants import MUMBLE_DEFAULT_PORT
from servers.mumble.channel_manager import MumbleChannelManager
from servers.mumble.paths import find_murmur_binary, resolve_murmur_dir
from servers.process_server import ProcessServerController, ProcessStartCancelled, ProcessStartWorker
from utils.network import port_open

LOGGER = logging.getLogger(__name__)

_STARTUP_TIMEOUT = 30  # seconds to wait for port to become available

# Murmur >= 1.6 changed argument style
_NEW_OPTS_MIN_VERSION = (1, 6)

_VERSION_RE = re.compile(r'(\d+)\.(\d+)\.(\d+)')

# macOS: "Bad CPU type in executable" (x86_64 binary on arm64 without Rosetta 2)
_EBADARCH = getattr(errno, 'EBADARCH', 86)


class _ServerStartWorker(ProcessStartWorker):
    """Runs in a QThread: starts Mumble Server and waits until the port is reachable."""

    def __init__(
        self, binary_path: Path, ini_path: Path, password: str, first_init: bool, port: int = MUMBLE_DEFAULT_PORT
    ):
        super().__init__()
        self._binary_path = binary_path
        self._ini_path = ini_path
        self._password = password
        self._first_init = first_init
        self._port = port

    def run(self):
        try:
            binary = str(self._binary_path)
            ini_path = str(self._ini_path)

            version = self._detect_murmur_version(binary)
            new_opts = self._use_new_opts(version)
            ini_flag = '--ini' if new_opts else '-ini'
            supw_flag = '--set-su-pw' if new_opts else '-supw'
            fg_flag = '--foreground' if new_opts else '-fg'
            LOGGER.info(
                'Detected Murmur Server version: %s (using %s CLI options).',
                '.'.join(map(str, version)) if version else 'unknown',
                'new' if new_opts else 'legacy',
            )

            # Step 1: first_init → supw is one-shot, sets password in DB and exits
            if self._first_init:
                LOGGER.info('Setting Mumble Server superuser password (%s).', supw_flag)
                result = subprocess.run(
                    [binary, ini_flag, ini_path, supw_flag, self._password],
                    timeout=15,
                )
                if result.returncode not in (0, 1):
                    raise RuntimeError(f'{supw_flag} exited with unexpected returncode={result.returncode}.')
                LOGGER.info('Superuser password set successfully.')

            # Step 2: start the actual server process and wait until its port is reachable
            args = [binary, ini_flag, ini_path]
            if sys.platform == 'darwin':
                args.append(fg_flag)  # foreground mode required on macOS, otherwise daemonizes

            self._launch_and_wait(
                args,
                lambda: port_open(self._port),
                name='Mumble Server',
                timeout_s=_STARTUP_TIMEOUT,
                poll_interval_s=0.3,
            )
            self.started.emit()

        except ProcessStartCancelled:
            self.cancelled.emit()
        except OSError as e:
            if e.errno == _EBADARCH:
                message = (
                    f'Mumble Server binary {self._binary_path} was built for a different CPU architecture '
                    '(x86_64). On Apple Silicon install Rosetta 2 with:\n'
                    'softwareupdate --install-rosetta --agree-to-license'
                )
                LOGGER.error(message)
                self.error.emit(message)
                return
            LOGGER.error('Failed to start Mumble Server: %s', e, exc_info=True)
            self.error.emit(str(e))
        except Exception as e:
            LOGGER.error('Failed to start Mumble Server: %s', e, exc_info=True)
            self.error.emit(str(e))

    # TODO Should be removed in later version
    @staticmethod
    def _detect_murmur_version(binary: str) -> tuple[int, int, int] | None:
        """Try to determine the Murmur Server version by invoking it with a version flag.

        Tries both the legacy `-version` and the new `--version` flag, since we don't
        yet know which style the binary understands. Returns None if the version
        could not be determined (caller should then fall back to legacy short options).
        """
        for flag in ('-version', '--version'):
            try:
                result = subprocess.run(
                    [binary, flag],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                output = f'{result.stdout}\n{result.stderr}'
                match = _VERSION_RE.search(output)
                if match:
                    major, minor, patch = (int(part) for part in match.groups())
                    return major, minor, patch
            except (OSError, subprocess.TimeoutExpired, subprocess.SubprocessError) as e:
                LOGGER.debug('Version detection via %s failed: %s', flag, e)

        LOGGER.warning('Could not determine Murmur Server version, falling back to legacy CLI options.')
        return None

    @staticmethod
    def _use_new_opts(version: tuple[int, int, int] | None) -> bool:
        return version is not None and version[:2] >= _NEW_OPTS_MIN_VERSION


class MumbleServerController(ProcessServerController):
    """Manages the lifecycle of a local Mumble Server process.

    Additional signals (see `ProcessServerController` for the common ones):
        channels_synced (): Emitted when the language channels have been created/removed.
        channels_sync_error (str): Emitted when syncing the channels failed.
    """

    channels_synced = Signal()
    channels_sync_error = Signal(str)

    server_name = 'Mumble server'

    def __init__(self, install_dir: Path, parent=None):
        super().__init__(install_dir, parent)
        self._channel_manager: MumbleChannelManager | None = None
        self._superuser_password: str | None = None
        self._port = MUMBLE_DEFAULT_PORT
        self._channel_task_lock = threading.Lock()
        self._needs_channel_cleanup = False
        self._channel_generation = 0
        self._channel_tasks = 0
        self._channel_state_lock = threading.Lock()

    def has_active_resources(self) -> bool:
        with self._channel_state_lock:
            return super().has_active_resources() or self._channel_tasks > 0

    def reset_server_settings(self) -> None:
        self._superuser_password = None
        self._needs_channel_cleanup = False
        self._channel_generation += 1

    def is_installed(self) -> bool:
        """Returns True if a Mumble Server binary is available (own install dir or default location)."""
        return find_murmur_binary(resolve_murmur_dir(self._install_dir)) is not None

    def start(self, password: str, first_init: bool = False, port: int = MUMBLE_DEFAULT_PORT):
        """Start Mumble Server asynchronously.

        Args:
            password: The superuser password (used only when first_init=True).
            port: Port for the managed Mumble server.
            first_init: True → pass --supw to set the password in Mumble Server's DB.
        """
        self._superuser_password = password
        if self.is_running():
            LOGGER.debug('Mumble Server already running, skipping start.')
            self.server_started.emit()
            return
        if self._is_starting():
            LOGGER.debug('Mumble Server start already in progress.')
            return

        binary_dir = resolve_murmur_dir(self._install_dir)
        binary = find_murmur_binary(binary_dir)
        if binary is None:
            msg = f'Mumble Server binary not found in {self._install_dir} or default install location.'
            LOGGER.error(msg)
            self.server_error.emit(msg)
            return

        self._port = port
        ini_path = self._ensure_ini(self._install_dir, port)

        self.status_changed.emit('Starting Mumble server…')
        self._start_worker_thread(_ServerStartWorker(binary, ini_path, password, first_init, port))

    def stop(self):
        """Stop the running Mumble Server process."""
        self._channel_generation += 1
        if self._cancel_start():
            self.status_changed.emit('Stopping Mumble server…')
        if self._channel_manager is not None:
            self._channel_manager.disconnect()
            self._channel_manager = None

        if not self.is_running():
            LOGGER.debug('Mumble Server not running, nothing to stop.')
            return

        LOGGER.info('Stopping Mumble Server…')
        self.status_changed.emit('Stopping Mumble server…')
        self._terminate_process()
        self.status_changed.emit('Mumble server stopped.')
        LOGGER.info('Mumble Server stopped.')
        self.server_stopped.emit()

    def sync_channels(self, target_languages: set[str], source_channel: str | None = None) -> None:
        """Create/remove language channels on the embedded server to match *target_languages*.

        Runs asynchronously (connect + sync happen entirely in a background
        thread); emits `channels_synced` on completion or `channels_sync_error`
        if the sync could not be performed.
        """
        if not self.is_running():
            LOGGER.debug('sync_channels: server not running, skipping.')
            self.channels_sync_error.emit('Mumble server is not running.')
            return

        self._run_channel_manager_task(
            'MumbleChannelSync',
            action=lambda manager: self._sync_channels(manager, target_languages, source_channel),
            track_for_cancellation=True,
            on_success=self.channels_synced.emit,
            on_error=self.channels_sync_error.emit,
        )

    def _on_server_ready(self):
        self._needs_channel_cleanup = True
        self._clear_root_channels()

    def _clear_channels_if_needed(self, manager: MumbleChannelManager) -> None:
        if self._needs_channel_cleanup:
            manager.remove_all_channels()
            self._needs_channel_cleanup = False

    def _sync_channels(self, manager: MumbleChannelManager, languages: set[str], source_channel: str | None) -> None:
        self._clear_channels_if_needed(manager)
        manager.sync_channels(languages, source_channel)

    def _clear_root_channels(self) -> None:
        """Wipe any leftover root-level language channels right when the
        Mumble server (re-)starts, before anyone calls `sync_channels()`.

        Uses its own short-lived SuperUser connection (connect → wipe →
        disconnect), independent of the one `sync_channels()` opens later.
        """
        self._run_channel_manager_task(
            'MumbleClearChannels',
            action=self._clear_channels_if_needed,
        )

    def _run_channel_manager_task(
        self,
        task_name: str,
        action,
        *,
        track_for_cancellation: bool = False,
        on_success=None,
        on_error=None,
    ) -> None:
        """Run *action(manager)* against a fresh SuperUser channel-manager connection.

        Connects, runs the action and disconnects again — all in a background
        daemon thread, so no part of it ever blocks the UI thread. The SuperUser
        connection is only needed to set up channels/ACLs (AI translators
        authenticate via access token, see `MumbleChannelManager`), so it's
        always torn down again immediately after *action* completes.

        If *track_for_cancellation* is True, the manager is exposed via
        `self._channel_manager` while connected, so `stop()` can disconnect it
        early if the server is stopped while the task is still running.
        """
        password = self._superuser_password
        generation = self._channel_generation
        if password is None:
            msg = f'{task_name}: no superuser password stored.'
            LOGGER.warning(msg)
            if on_error is not None:
                on_error(msg)
            return

        def _execute():
            if generation != self._channel_generation:
                return
            manager = MumbleChannelManager(host='127.0.0.1', port=self._port, password=password)
            try:
                if not manager.connect():
                    raise RuntimeError(f'{task_name}: could not connect channel manager.')
                if generation != self._channel_generation:
                    return
                if track_for_cancellation:
                    self._channel_manager = manager
                action(manager)
                if on_success is not None and generation == self._channel_generation:
                    on_success()
            except Exception as e:
                LOGGER.error('%s: error: %s', task_name, e, exc_info=True)
                if on_error is not None and generation == self._channel_generation:
                    on_error(str(e))
            finally:
                if track_for_cancellation and self._channel_manager is manager:
                    self._channel_manager = None
                manager.disconnect()

        def _run():
            try:
                with self._channel_task_lock:
                    _execute()
            finally:
                with self._channel_state_lock:
                    self._channel_tasks -= 1
                self.shutdown_finished.emit()

        with self._channel_state_lock:
            self._channel_tasks += 1
        try:
            threading.Thread(target=_run, daemon=True, name=task_name).start()
        except Exception:
            with self._channel_state_lock:
                self._channel_tasks -= 1
            raise

    @staticmethod
    def _ensure_ini(install_dir: Path, port: int = MUMBLE_DEFAULT_PORT) -> Path:
        """Create murmur.ini or update its port while preserving other settings."""
        ini_path = install_dir / 'murmur.ini'
        db_path = install_dir / 'murmur.sqlite'
        log_path = install_dir / 'murmur.log'

        if not ini_path.exists():
            welcometext = (
                '<br />Welcome to <b>Live Translation</b>!<br />'
                'Join a language channel to listen to the live translation.<br />'
            )
            # Murmur parses the ini with QSettings, which treats backslashes as escape
            # characters, so Windows paths must use forward slashes.
            ini_path.write_text(
                f'database="{db_path.as_posix()}"\n'
                f'logfile="{log_path.as_posix()}"\n'
                f'port={port}\n'
                'allowping=true\n'
                'registerName=Live Translation\n'
                f'welcometext={welcometext}\n',
                encoding='utf-8',
            )
            LOGGER.info('Created murmur.ini at %s', ini_path)
        else:
            content = ini_path.read_text(encoding='utf-8')
            lines = content.splitlines(keepends=True)
            section_start = next(
                (index for index, line in enumerate(lines) if re.match(r'^[ \t]*\[', line)),
                len(lines),
            )
            port_indexes = [
                index
                for index, line in enumerate(lines[:section_start])
                if re.match(r'^[ \t]*port[ \t]*=', line, re.IGNORECASE)
            ]
            if port_indexes:
                for index in port_indexes:
                    line_ending = (
                        '\r\n' if lines[index].endswith('\r\n') else '\n' if lines[index].endswith('\n') else ''
                    )
                    lines[index] = f'port={port}{line_ending}'
                updated_content = ''.join(lines)
            elif section_start < len(lines):
                lines.insert(section_start, f'port={port}\n')
                updated_content = ''.join(lines)
            else:
                separator = '' if not content or content.endswith(('\n', '\r')) else '\n'
                updated_content = f'{content}{separator}port={port}\n'

            if updated_content != content:
                ini_path.write_text(updated_content, encoding='utf-8')

        return ini_path
