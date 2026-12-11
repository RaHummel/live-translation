import ctypes as real_ctypes
import unittest
from unittest.mock import MagicMock, patch

from servers import windows_firewall
from servers.windows_firewall import (
    FirewallCheckWorker,
    FirewallRule,
    add_firewall_rules_elevated,
    firewall_rules_exist,
)


def _mock_ctypes() -> MagicMock:
    """A MagicMock standing in for the `ctypes` module, keeping `sizeof`/`byref` real
    (they work fine on any OS) while stubbing out the Windows-only `windll` bits."""
    mock = MagicMock()
    mock.sizeof = real_ctypes.sizeof
    mock.byref = real_ctypes.byref
    mock.windll.kernel32.WaitForSingleObject.return_value = 0
    return mock


class TestFirewallRulesExist(unittest.TestCase):
    @patch('servers.windows_firewall.sys.platform', 'darwin')
    def test_returns_false_on_non_windows(self):
        self.assertFalse(firewall_rules_exist(64738))

    @patch('servers.windows_firewall.subprocess.run')
    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_true_when_both_rules_found(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout='Rule Name: LiveTranslation Mumble TCP 64738\n----\n Rule Name: LiveTranslation Mumble UDP 64738'
        )
        self.assertTrue(firewall_rules_exist(64738))
        self.assertEqual(mock_run.call_count, 2)

    @patch('servers.windows_firewall.subprocess.run')
    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_false_when_rule_missing(self, mock_run):
        mock_run.return_value = MagicMock(stdout='No rules match the specified criteria.\n')
        self.assertFalse(firewall_rules_exist(64738))

    @patch('servers.windows_firewall.subprocess.run', side_effect=OSError('netsh missing'))
    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_false_on_query_error(self, _mock_run):
        self.assertFalse(firewall_rules_exist(64738))


class TestAddFirewallRulesElevated(unittest.TestCase):
    @patch('servers.windows_firewall.sys.platform', 'darwin')
    def test_returns_false_on_non_windows(self):
        success, error = add_firewall_rules_elevated(64738)
        self.assertFalse(success)
        self.assertIn('Windows', error)

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_false_when_uac_denied(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:
            mock_ctypes.windll.shell32.ShellExecuteExW.return_value = False
            mock_ctypes.GetLastError.return_value = 1223

            success, error = add_firewall_rules_elevated(64738)

            self.assertFalse(success)
            self.assertIn('denied', error)

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_true_on_success(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:

            def fake_shell_execute(execute_info_ref):
                execute_info_ref._obj.hProcess = 12345  # fake non-null process handle
                return True

            def fake_get_exit_code(_handle, exit_code_ref):
                exit_code_ref._obj.value = 0
                return True

            mock_ctypes.windll.shell32.ShellExecuteExW.side_effect = fake_shell_execute
            mock_ctypes.windll.kernel32.GetExitCodeProcess.side_effect = fake_get_exit_code

            success, error = add_firewall_rules_elevated(64738)

            self.assertTrue(success)
            self.assertEqual(error, '')
            mock_ctypes.windll.kernel32.WaitForSingleObject.assert_called_once()
            mock_ctypes.windll.kernel32.CloseHandle.assert_called_once()

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_false_when_netsh_exits_with_error(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:

            def fake_shell_execute(execute_info_ref):
                execute_info_ref._obj.hProcess = 12345
                return True

            def fake_get_exit_code(_handle, exit_code_ref):
                exit_code_ref._obj.value = 1
                return True

            mock_ctypes.windll.shell32.ShellExecuteExW.side_effect = fake_shell_execute
            mock_ctypes.windll.kernel32.GetExitCodeProcess.side_effect = fake_get_exit_code

            success, error = add_firewall_rules_elevated(64738)

            self.assertFalse(success)
            self.assertIn('error code', error)

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_returns_false_when_process_handle_missing(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:
            # hProcess stays 0 (falsy) — ShellExecuteExW "succeeded" but gave no handle back.
            mock_ctypes.windll.shell32.ShellExecuteExW.return_value = True

            success, error = add_firewall_rules_elevated(64738)

            self.assertFalse(success)
            self.assertIn('monitor', error)

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_failed_wait_is_not_reported_as_success(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:

            def execute(info):
                info._obj.hProcess = 12345
                return True

            mock_ctypes.windll.shell32.ShellExecuteExW.side_effect = execute
            mock_ctypes.windll.kernel32.WaitForSingleObject.return_value = 0xFFFFFFFF
            success, error = add_firewall_rules_elevated(64738)
            self.assertFalse(success)
            self.assertIn('wait', error)
            mock_ctypes.windll.kernel32.CloseHandle.assert_called_once()

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_failed_exit_code_query_is_not_reported_as_success(self):
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:

            def execute(info):
                info._obj.hProcess = 12345
                return True

            mock_ctypes.windll.shell32.ShellExecuteExW.side_effect = execute
            mock_ctypes.windll.kernel32.GetExitCodeProcess.return_value = False
            success, error = add_firewall_rules_elevated(64738)
            self.assertFalse(success)
            self.assertIn('exit code', error)
            mock_ctypes.windll.kernel32.CloseHandle.assert_called_once()


class TestCustomFirewallRules(unittest.TestCase):
    @patch('servers.windows_firewall.subprocess.run')
    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_custom_rules_are_queried(self, mock_run):
        rules = [FirewallRule('Web TCP 8080', 'TCP', 8080), FirewallRule('ICE UDP 8189', 'UDP', 8189)]
        mock_run.return_value = MagicMock(stdout='Rule Name: Web TCP 8080\nRule Name: ICE UDP 8189')
        self.assertTrue(firewall_rules_exist(8080, rules))
        queried = [call.args[0][-1] for call in mock_run.call_args_list]
        self.assertEqual(queried, ['name=Web TCP 8080', 'name=ICE UDP 8189'])

    @patch('servers.windows_firewall.sys.platform', 'win32')
    def test_custom_rules_build_netsh_command(self):
        rules = [FirewallRule('Web TCP 8080', 'TCP', 8080), FirewallRule('ICE UDP 8189', 'UDP', 8189)]
        with patch.object(windows_firewall, 'ctypes', _mock_ctypes()) as mock_ctypes:
            captured = {}

            def fake_shell_execute(execute_info_ref):
                captured['params'] = execute_info_ref._obj.lpParameters
                execute_info_ref._obj.hProcess = 1
                return True

            def fake_get_exit_code(_handle, exit_code_ref):
                exit_code_ref._obj.value = 0
                return True

            mock_ctypes.windll.shell32.ShellExecuteExW.side_effect = fake_shell_execute
            mock_ctypes.windll.kernel32.GetExitCodeProcess.side_effect = fake_get_exit_code

            success, _ = add_firewall_rules_elevated(8080, rules)

        self.assertTrue(success)
        self.assertIn('name="Web TCP 8080" dir=in action=allow protocol=TCP localport=8080', captured['params'])
        self.assertIn('name="ICE UDP 8189" dir=in action=allow protocol=UDP localport=8189', captured['params'])


class TestFirewallCheckWorker(unittest.TestCase):
    @patch('servers.windows_firewall.firewall_rules_exist', return_value=True)
    def test_emits_true_when_rules_exist(self, mock_exists):
        rules = [FirewallRule('Web TCP 8080', 'TCP', 8080)]
        worker = FirewallCheckWorker(8080, rules=rules)
        results = []
        worker.finished.connect(results.append)

        worker.run()

        mock_exists.assert_called_once_with(8080, rules)
        self.assertEqual(results, [True])

    @patch('servers.windows_firewall.firewall_rules_exist', return_value=False)
    def test_emits_false_when_rules_missing(self, mock_exists):
        worker = FirewallCheckWorker(64738)
        results = []
        worker.finished.connect(results.append)

        worker.run()

        mock_exists.assert_called_once_with(64738, None)
        self.assertEqual(results, [False])
