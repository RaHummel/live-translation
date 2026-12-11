"""Shared base for installers that download a binary from the latest GitHub release."""

import json
import logging
import tempfile
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Signal

LOGGER = logging.getLogger(__name__)

_USER_AGENT = 'LiveTranslation-App'


class ReleaseInstaller(QObject):
    """Downloads the matching asset of the latest GitHub release and installs it.

    Subclasses set ``github_api_url`` / ``display_name`` and implement ``_asset_suffix``,
    ``_asset_matches`` and ``_install``. ``run()`` is meant to be executed in a worker thread.

    Signals:
        progress (int): Download progress 0–100.
        finished (bool, str): True + empty string on success, False + error message on failure.
    """

    progress = Signal(int)
    finished = Signal(bool, str)

    github_api_url: str = ''
    display_name: str = 'binary'

    def __init__(self, install_dir: Path, parent=None):
        super().__init__(parent)
        self._install_dir = install_dir

    def run(self) -> None:
        """Fetch, download and install the asset. Run in a worker thread."""
        tmp_path: Path | None = None
        try:
            self._install_dir.mkdir(parents=True, exist_ok=True)
            self._check_platform()

            asset = self._find_asset(self._fetch_latest_release().get('assets', []))
            tmp_path = self._download(asset)

            self._install(tmp_path)

            self.progress.emit(100)
            LOGGER.info('%s installed successfully.', self.display_name)
            self.finished.emit(True, '')
        except Exception as e:
            LOGGER.error('%s install failed: %s', self.display_name, e, exc_info=True)
            self.finished.emit(False, str(e))
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Hooks for subclasses
    # ------------------------------------------------------------------

    def _check_platform(self) -> None:
        """Raise RuntimeError if the current platform is not supported."""

    def _asset_matches(self, name: str) -> bool:
        raise NotImplementedError

    def _install(self, downloaded_file: Path) -> None:
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Shared steps
    # ------------------------------------------------------------------

    def _fetch_latest_release(self) -> dict:
        LOGGER.info('Fetching latest %s release info from GitHub...', self.display_name)
        req = urllib.request.Request(
            self.github_api_url,
            headers={'User-Agent': _USER_AGENT, 'Accept': 'application/json'},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())

    def _find_asset(self, assets: list[dict]) -> dict:
        asset = next((a for a in assets if self._asset_matches(a['name'])), None)
        if asset is None:
            available = [a['name'] for a in assets]
            raise RuntimeError(f'No matching {self.display_name} asset found.\nAvailable assets: {available}')
        return asset

    def _download(self, asset: dict) -> Path:
        """Downloads *asset* to a temp file (with progress reporting) and returns its path."""
        download_url = asset['browser_download_url']
        asset_name = asset['name']
        total_size = asset.get('size', 0)
        LOGGER.info('Downloading %s (%s bytes) from %s', asset_name, total_size, download_url)

        suffix = ''.join(Path(asset_name).suffixes) or '.bin'
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)

        req = urllib.request.Request(download_url, headers={'User-Agent': _USER_AGENT})
        chunk_size = 64 * 1024
        downloaded = 0

        try:
            with urllib.request.urlopen(req, timeout=30) as resp, tmp_path.open('wb') as out:
                if total_size <= 0:
                    content_length = resp.headers.get('Content-Length')
                    if content_length and content_length.isdigit():
                        total_size = int(content_length)
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        pct = int(min(downloaded, total_size) * 100 / total_size)
                        self.progress.emit(min(pct, 99))
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        self.progress.emit(99)
        return tmp_path
