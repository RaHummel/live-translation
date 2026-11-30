import logging
import os
import platform
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

from constants import MEDIAMTX_BINARY
from utils.github_installer import GitHubReleaseInstaller

LOGGER = logging.getLogger(__name__)

GITHUB_API_URL = 'https://api.github.com/repos/bluenviron/mediamtx/releases/latest'


def platform_asset_suffix(system: str | None = None, machine: str | None = None) -> str | None:
    """Returns the MediaMTX release asset suffix for the current (or given) platform.

    MediaMTX release assets are named like `mediamtx_v1.x.y_darwin_arm64.tar.gz`.
    """
    system = system or sys.platform
    machine = (machine or platform.machine()).lower()
    arch = {
        'x86_64': 'amd64',
        'amd64': 'amd64',
        'arm64': 'arm64',
        'aarch64': 'arm64',
    }.get(machine)
    if arch is None:
        return None
    if system == 'darwin':
        return f'_darwin_{arch}.tar.gz'
    if system == 'win32':
        return f'_windows_{arch}.zip'
    if system.startswith('linux'):
        return f'_linux_{arch}.tar.gz'
    return None


class MediaMTXInstaller(GitHubReleaseInstaller):
    """Downloads and installs the MediaMTX binary from GitHub Releases (see `GitHubReleaseInstaller`)."""

    github_api_url = GITHUB_API_URL
    display_name = 'MediaMTX'

    def _check_platform(self) -> None:
        if platform_asset_suffix() is None:
            raise RuntimeError(f'Unsupported platform: {sys.platform} / {platform.machine()}')

    def _asset_matches(self, name: str) -> bool:
        suffix = platform_asset_suffix()
        return suffix is not None and self.matches_suffix(name, suffix)

    def _install(self, downloaded_file: Path) -> None:
        self.extract_binary(downloaded_file, self._install_dir)

    @staticmethod
    def matches_suffix(name: str, suffix: str) -> bool:
        return name.startswith('mediamtx_') and name.endswith(suffix)

    @staticmethod
    def extract_binary(archive_path: Path, install_dir: Path) -> Path:
        """Extract only the MediaMTX binary (and its license) from *archive_path* into *install_dir*."""
        target = install_dir / MEDIAMTX_BINARY
        wanted = {MEDIAMTX_BINARY: target, 'LICENSE': install_dir / 'LICENSE'}

        if zipfile.is_zipfile(archive_path):
            with zipfile.ZipFile(archive_path) as zf:
                for info in zf.infolist():
                    dest = wanted.get(Path(info.filename).name)
                    if dest is not None and not info.is_dir():
                        with zf.open(info) as src, open(dest, 'wb') as dst:
                            shutil.copyfileobj(src, dst)
        else:
            with tarfile.open(archive_path, 'r:*') as tf:
                for member in tf.getmembers():
                    dest = wanted.get(Path(member.name).name)
                    if dest is not None and member.isfile():
                        member_file = tf.extractfile(member)
                        if member_file is None:
                            continue
                        with member_file, open(dest, 'wb') as dst:
                            shutil.copyfileobj(member_file, dst)

        if not target.is_file():
            raise RuntimeError(f'"{MEDIAMTX_BINARY}" not found in downloaded archive.')

        if sys.platform != 'win32':
            os.chmod(target, 0o755)
        LOGGER.info(f'MediaMTX binary installed to {target}')
        return target
