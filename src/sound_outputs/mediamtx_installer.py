import json
import logging
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from constants import MEDIAMTX_BINARY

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


class MediaMTXInstaller(QObject):
    """Downloads and installs the MediaMTX binary from GitHub Releases.

    Signals:
        progress (int): Download progress 0–100.
        finished (bool, str): True + empty string on success, False + error message on failure.
    """

    progress = Signal(int)
    finished = Signal(bool, str)

    def __init__(self, install_dir: Path, parent=None):
        super().__init__(parent)
        self._install_dir = install_dir

    def run(self):
        """Fetch, download and extract MediaMTX. Run in a worker thread."""
        tmp_path: Path | None = None
        try:
            self._install_dir.mkdir(parents=True, exist_ok=True)

            suffix = platform_asset_suffix()
            if suffix is None:
                raise RuntimeError(f'Unsupported platform: {sys.platform} / {platform.machine()}')

            LOGGER.info('Fetching latest MediaMTX release info from GitHub...')
            req = urllib.request.Request(
                GITHUB_API_URL,
                headers={'User-Agent': 'LiveTranslation-App', 'Accept': 'application/json'},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                release = json.loads(resp.read().decode())

            assets = release.get('assets', [])
            asset = next((a for a in assets if self._asset_matches(a['name'], suffix)), None)
            if asset is None:
                available = [a['name'] for a in assets]
                raise RuntimeError(f'No MediaMTX asset found matching "{suffix}".\nAvailable assets: {available}')

            download_url = asset['browser_download_url']
            total_size = asset.get('size', 0)
            LOGGER.info(f'Downloading {asset["name"]} ({total_size} bytes) from {download_url}')

            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = Path(tmp.name)

            def reporthook(block_num: int, block_size: int, file_size: int):
                size = file_size if file_size > 0 else total_size
                if size > 0:
                    pct = int(min(block_num * block_size, size) * 100 / size)
                    self.progress.emit(min(pct, 99))

            urllib.request.urlretrieve(download_url, tmp_path, reporthook=reporthook)
            self.progress.emit(99)

            self.extract_binary(tmp_path, self._install_dir)

            self.progress.emit(100)
            LOGGER.info('MediaMTX installed successfully.')
            self.finished.emit(True, '')
        except Exception as e:
            LOGGER.error(f'MediaMTX install failed: {e}', exc_info=True)
            self.finished.emit(False, str(e))
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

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

    @staticmethod
    def _asset_matches(name: str, suffix: str) -> bool:
        return name.startswith('mediamtx_') and name.endswith(suffix)
