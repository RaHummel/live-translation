import json
import logging
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from servers.mumble.paths import get_windows_mumble_dir
from servers.release_installer import ReleaseInstaller

LOGGER = logging.getLogger(__name__)

GITHUB_RELEASES_API_URL = 'https://api.github.com/repos/mumble-voip/mumble/releases?per_page=100'


class MumbleInstaller(ReleaseInstaller):
    """Downloads and installs the Mumble server binary from GitHub Releases (see `ReleaseInstaller`)."""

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

    def _fetch_latest_release(self) -> dict:
        releases = [
            release for release in self._fetch_releases() if not release.get('draft') and not release.get('prerelease')
        ]
        if not releases:
            raise RuntimeError('No stable Mumble releases found.')

        release = (
            next(
                (r for r in releases if any(self._asset_matches(a['name']) for a in r.get('assets', []))),
                releases[0],
            )
            if sys.platform == 'darwin'
            else releases[0]
        )
        if release is not releases[0]:
            LOGGER.warning(
                'No matching Mumble server asset in the latest stable release; using release %s.',
                release.get('tag_name', 'without a tag'),
            )
        return release

    @staticmethod
    def _fetch_releases() -> list[dict]:
        request = urllib.request.Request(
            GITHUB_RELEASES_API_URL,
            headers={'User-Agent': 'LiveTranslation-App', 'Accept': 'application/json'},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode())
