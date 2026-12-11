"""Removal of the two local output servers and their managed data directories."""

import logging
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QObject, Signal

from servers.mumble.paths import get_windows_mumble_dir
from servers.windows_firewall import run_elevated

LOGGER = logging.getLogger(__name__)

ServerKind = Literal['mumble', 'webrtc']
_DIRECTORIES = {'mumble': 'murmur', 'webrtc': 'mediamtx'}
_SERVER_UPGRADE_CODE = '{03E9476F-0F75-4661-BFC9-A9DAEB23D3A0}'
_PRODUCT_CODE = re.compile(r'\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}')


def uninstall_pending_path(server: ServerKind, app_dir: Path) -> Path:
    """Keep interrupted cleanup retryable even after removal of the binary and an app restart."""
    return app_dir / f'.{_DIRECTORIES[server]}-uninstall-pending'


def windows_mumble_uninstall_command() -> tuple[str, str] | None:
    """Find the official server's WiX bundle, or its MSI product, never the client."""
    if sys.platform != 'win32':
        raise RuntimeError('The systemwide Mumble Server uninstaller is only supported on Windows.')
    import winreg

    msi_command = None
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                root = winreg.OpenKey(
                    hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall', 0, winreg.KEY_READ | view
                )
            except FileNotFoundError:
                continue
            with root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    key_name = winreg.EnumKey(root, index)
                    with winreg.OpenKey(root, key_name) as key:

                        def value(name: str):
                            try:
                                return winreg.QueryValueEx(key, name)[0]
                            except FileNotFoundError:
                                return None

                        if value('DisplayName') != 'Mumble Server':
                            continue
                        upgrade_codes = value('BundleUpgradeCode')
                        if isinstance(upgrade_codes, str):
                            upgrade_codes = [upgrade_codes]
                        if isinstance(upgrade_codes, list) and any(
                            isinstance(code, str) and code.upper() == _SERVER_UPGRADE_CODE for code in upgrade_codes
                        ):
                            command = value('UninstallString')
                            match = re.fullmatch(r'"([^"]+)"(?:\s+.*)?', command) if isinstance(command, str) else None
                            if match is None:
                                raise RuntimeError('Invalid registered Mumble Server uninstaller.')
                            executable = Path(match.group(1))
                            if (
                                not executable.is_absolute()
                                or not executable.name.lower().startswith('mumble_server-')
                                or executable.suffix.lower() != '.exe'
                                or not executable.is_file()
                            ):
                                raise RuntimeError('The registered Mumble Server uninstaller is missing or invalid.')
                            return str(executable), '/uninstall /quiet /norestart'
                        if (
                            value('WindowsInstaller') == 1
                            and value('Publisher') == 'Mumble VoIP'
                            and _PRODUCT_CODE.fullmatch(key_name)
                        ):
                            system_root = Path(os.environ['SYSTEMROOT'])
                            msi_command = (
                                str(system_root / 'System32' / 'msiexec.exe'),
                                f'/x {key_name} /qn /norestart',
                            )
    return msi_command


class ServerUninstaller(QObject):
    finished = Signal(bool, str)

    def __init__(self, server: ServerKind, app_dir: Path):
        super().__init__()
        self.server = server
        self._app_dir = app_dir

    def run(self) -> None:
        try:
            self._uninstall()
        except Exception as error:
            LOGGER.error('%s uninstall failed: %s', self.server, error, exc_info=True)
            self.finished.emit(False, str(error))
        else:
            LOGGER.info('%s server components and local data removed.', self.server)
            self.finished.emit(True, '')

    def _uninstall(self) -> None:
        directory = self._app_dir / _DIRECTORIES[self.server]
        # Reject redirected directories before invoking a systemwide uninstaller.
        if directory.is_symlink() or directory.is_junction() or directory.resolve().parent != self._app_dir.resolve():
            raise RuntimeError(f'Refusing to remove a redirected server directory: {directory}')
        pending = uninstall_pending_path(self.server, self._app_dir)
        if pending.is_symlink() or (pending.exists() and not pending.is_file()):
            raise RuntimeError(f'Invalid server cleanup marker: {pending}')
        if not pending.exists():
            pending.touch(exist_ok=False)

        if self.server == 'mumble' and sys.platform == 'win32':
            command = windows_mumble_uninstall_command()
            if command is None:
                if get_windows_mumble_dir() is not None:
                    raise RuntimeError('No official Mumble Server uninstaller found. Local data was not removed.')
            else:
                executable, parameters = command
                success, error = run_elevated(executable, parameters, 'Mumble Server uninstaller', (0, 3010))
                if not success:
                    raise RuntimeError(error)
                if get_windows_mumble_dir() is not None:
                    raise RuntimeError('Mumble Server is still installed. Local data was not removed.')

        if directory.exists():
            try:
                shutil.rmtree(directory)
            except OSError as error:
                raise RuntimeError(
                    f'Server removal is incomplete: could not remove local data in {directory}:\n{error}\n'
                    'Retry Uninstall to finish cleanup.'
                ) from error
