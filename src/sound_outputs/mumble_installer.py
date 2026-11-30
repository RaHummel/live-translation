import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from utils.github_installer import GitHubReleaseInstaller
from utils.mumble_paths import get_windows_mumble_dir
from utils.windows_firewall import FirewallRule, add_firewall_rules_elevated

LOGGER = logging.getLogger(__name__)

GITHUB_API_URL = 'https://api.github.com/repos/mumble-voip/mumble/releases/latest'


class MumbleInstaller(GitHubReleaseInstaller):
    """Downloads and installs the Mumble server binary from GitHub Releases (see `GitHubReleaseInstaller`)."""

    github_api_url = GITHUB_API_URL
    display_name = 'Mumble server'

    def __init__(self, install_dir: Path, parent=None):
        super().__init__(install_dir, parent)
        # Actual directory the binary ended up in. Normally equal to `_install_dir`,
        # but on Windows the installer may ignore our custom path and fall back to
        # its own default location (see `_install_windows`). Read this after
        # `finished` has been emitted to find out where the server really lives.
        self.resolved_install_dir: Path = install_dir

    def _check_platform(self) -> None:
        if sys.platform not in ('darwin', 'win32'):
            raise RuntimeError(f'Unsupported platform: {sys.platform}')

    def _install(self, downloaded_file: Path) -> None:
        if sys.platform == 'darwin':
            self._extract_macos(downloaded_file)
        else:
            self._install_windows(downloaded_file)

    def _extract_macos(self, archive_path: Path):
        """Copy murmurd binary to install dir and set executable bit."""
        target = self._install_dir / 'murmurd'
        shutil.copy2(archive_path, target)
        os.chmod(target, 0o755)
        LOGGER.info(f'murmurd installed to {target}')

    def _install_windows(self, exe_path: Path):
        """Install the Mumble server via the silent NSIS installer.

        The official Mumble Windows installer does not honor a custom
        target-directory switch — it always installs to its own default
        location.

        Raises:
            RuntimeError: If the installer fails or the binary cannot be
                found afterward, so `run()` doesn't mistakenly report success.
        """
        result = subprocess.run(
            [str(exe_path), '/S'],
            timeout=120,
        )
        if result.returncode != 0:
            raise RuntimeError(f'Mumble installer exited with returncode={result.returncode}.')

        found_dir = get_windows_mumble_dir()
        if found_dir is None:
            raise RuntimeError('Mumble Server binary not found in any default install location after installation.')

        self.resolved_install_dir = found_dir
        LOGGER.info(f'Mumble Server installed to default location {found_dir}.')

    def _asset_matches(self, name: str) -> bool:
        """Returns True if the asset name matches the current platform."""
        if not name.startswith('mumble_server'):
            return False
        if sys.platform == 'darwin':
            return name.endswith('.x64.macos')
        elif sys.platform == 'win32':
            return name.endswith('.x64.exe')
        return False


class FirewallRuleWorker(QObject):
    """Runs in a QThread: adds Windows Firewall inbound rules (default: Mumble TCP+UDP for *port*).

    Signals:
        finished (bool, str): True + empty string on success, False + error message on failure.
    """

    finished = Signal(bool, str)

    def __init__(self, port: int, parent=None, rules: list[FirewallRule] | None = None):
        super().__init__(parent)
        self._port = port
        self._rules = rules

    def run(self):
        """Add the firewall rules. Run in a worker thread (blocks until the elevated process exits)."""
        success, error_msg = add_firewall_rules_elevated(self._port, self._rules)
        self.finished.emit(success, error_msg)
