import ctypes
import logging
import subprocess
import sys
from ctypes import wintypes
from typing import NamedTuple

from PySide6.QtCore import QObject, Signal

LOGGER = logging.getLogger(__name__)

_RULE_NAME_TCP = 'LiveTranslation Mumble TCP {port}'
_RULE_NAME_UDP = 'LiveTranslation Mumble UDP {port}'


class FirewallRule(NamedTuple):
    name: str
    protocol: str  # 'TCP' or 'UDP'
    port: int


# ShellExecuteExW / SHELLEXECUTEINFOW constants
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NO_CONSOLE = 0x00008000
_SW_HIDE = 0
_INFINITE = 0xFFFFFFFF


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('fMask', ctypes.c_ulong),
        ('hwnd', wintypes.HWND),
        ('lpVerb', wintypes.LPCWSTR),
        ('lpFile', wintypes.LPCWSTR),
        ('lpParameters', wintypes.LPCWSTR),
        ('lpDirectory', wintypes.LPCWSTR),
        ('nShow', ctypes.c_int),
        ('hInstApp', wintypes.HINSTANCE),
        ('lpIDList', ctypes.c_void_p),
        ('lpClass', wintypes.LPCWSTR),
        ('hKeyClass', wintypes.HKEY),
        ('dwHotKey', wintypes.DWORD),
        ('hIcon', wintypes.HANDLE),
        ('hProcess', wintypes.HANDLE),
    ]


def mumble_firewall_rules(port: int) -> list[FirewallRule]:
    """Default TCP+UDP inbound rules for the Mumble server port."""
    return [
        FirewallRule(_RULE_NAME_TCP.format(port=port), 'TCP', port),
        FirewallRule(_RULE_NAME_UDP.format(port=port), 'UDP', port),
    ]


def firewall_rules_exist(port: int, rules: list[FirewallRule] | None = None) -> bool:
    """Return True if all inbound rules exist (default: Mumble TCP+UDP rules for *port*).

    Runs `netsh advfirewall firewall show rule`, which does not require
    administrator privileges.
    """
    if sys.platform != 'win32':
        return False

    rules = rules if rules is not None else mumble_firewall_rules(port)
    return all(_rule_exists(rule.name) for rule in rules)


def _rule_exists(rule_name: str) -> bool:
    try:
        result = subprocess.run(
            ['netsh', 'advfirewall', 'firewall', 'show', 'rule', f'name={rule_name}'],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return rule_name in result.stdout
    except Exception as e:
        LOGGER.warning('Failed to query firewall rule "%s": %s', rule_name, e)
        return False


def add_firewall_rules_elevated(port: int, rules: list[FirewallRule] | None = None) -> tuple[bool, str]:
    """Add inbound firewall rules (default: Mumble TCP+UDP for *port*), prompting for admin rights.

    Launches a single elevated `cmd.exe` (triggers the Windows UAC dialog)
    that runs all `netsh advfirewall firewall add rule` commands, then
    waits for it to finish.

    Returns:
        (success, error_message). error_message is empty on success.
    """
    if sys.platform != 'win32':
        return False, 'Firewall rules are only supported on Windows.'

    rules = rules if rules is not None else mumble_firewall_rules(port)
    command = ' && '.join(
        f'netsh advfirewall firewall add rule name="{rule.name}" dir=in action=allow '
        f'protocol={rule.protocol} localport={rule.port}'
        for rule in rules
    )
    parameters = f'/c {command}'
    success, error = run_elevated('cmd.exe', parameters, 'netsh')
    if success:
        LOGGER.info('Firewall rules %s added successfully.', [rule.name for rule in rules])
    return success, error


def run_elevated(
    executable: str, parameters: str, name: str, success_codes: tuple[int, ...] = (0,)
) -> tuple[bool, str]:
    """Run a Windows executable with UAC elevation and wait for its exit."""
    if sys.platform != 'win32':
        return False, 'Administrator elevation is only supported on Windows.'
    execute_info = _SHELLEXECUTEINFOW()
    execute_info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    execute_info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NO_CONSOLE
    execute_info.hwnd = None
    execute_info.lpVerb = 'runas'
    execute_info.lpFile = executable
    execute_info.lpParameters = parameters
    execute_info.lpDirectory = None
    execute_info.nShow = _SW_HIDE
    execute_info.hInstApp = None

    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    if not shell32.ShellExecuteExW(ctypes.byref(execute_info)):  # type: ignore[attr-defined]
        error_code = ctypes.GetLastError()
        LOGGER.error('ShellExecuteExW failed (elevation likely rejected): error=%d', error_code)
        if error_code == 1223:  # ERROR_CANCELLED — user clicked "No" on the UAC prompt
            return False, 'Administrator privileges were denied.'
        return False, f'Could not run {name} (error code {error_code}).'

    if not execute_info.hProcess:
        return False, f'Could not monitor the {name} process.'
    process_handle = wintypes.HANDLE(execute_info.hProcess)

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    try:
        if kernel32.WaitForSingleObject(process_handle, _INFINITE) != 0:  # type: ignore[attr-defined]
            return False, f'Could not wait for the {name} process.'
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(process_handle, ctypes.byref(exit_code)):  # type: ignore[attr-defined]
            return False, f'Could not determine the {name} exit code.'
    finally:
        kernel32.CloseHandle(process_handle)  # type: ignore[attr-defined]

    if exit_code.value not in success_codes:
        return False, f'{name} exited with error code {exit_code.value}.'

    return True, ''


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


class FirewallCheckWorker(QObject):
    """Runs in a QThread: checks whether Windows Firewall inbound rules exist.

    Signals:
        finished (bool): True if all rules exist, False otherwise.
    """

    finished = Signal(bool)

    def __init__(self, port: int, parent=None, rules: list[FirewallRule] | None = None):
        super().__init__(parent)
        self._port = port
        self._rules = rules

    def run(self):
        """Check whether the firewall rules exist. Run in a worker thread."""
        exists = firewall_rules_exist(self._port, self._rules)
        self.finished.emit(exists)
