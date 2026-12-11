import logging
import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.config_manager import ConfigManager
from config.model.config_models import WebRTCSettings
from constants import MEDIAMTX_ICE_UDP_PORT
from gui.qr_code_dialog import QrCodeDialog
from servers.uninstaller import uninstall_pending_path
from servers.webrtc.installer import MediaMTXInstaller
from servers.webrtc.paths import find_mediamtx_binary, get_mediamtx_dir
from servers.windows_firewall import FirewallCheckWorker, FirewallRule, FirewallRuleWorker
from utils.network import get_local_ip, normalize_hostname
from utils.qt_worker import run_in_thread

LOGGER = logging.getLogger(__name__)


def webrtc_firewall_rules(web_port: int) -> list[FirewallRule]:
    """Inbound rules needed so LAN clients can reach the web UI (TCP) and WebRTC media (UDP)."""
    return [
        FirewallRule(f'LiveTranslation WebUI TCP {web_port}', 'TCP', web_port),
        FirewallRule(f'LiveTranslation WebRTC UDP {MEDIAMTX_ICE_UDP_PORT}', 'UDP', MEDIAMTX_ICE_UDP_PORT),
    ]


class WebRTCWidget(QWidget):
    start_server_requested = Signal()
    stop_server_requested = Signal()
    uninstall_requested = Signal()
    installation_changed = Signal()

    def __init__(self, webrtc_settings: WebRTCSettings, parent=None):
        super().__init__(parent)
        self._settings = webrtc_settings
        self._install_dir = get_mediamtx_dir(ConfigManager.get_app_config_dir())
        self._url: str | None = None
        self.installing = False
        self._uninstall_allowed = True
        self._cleanup_pending = uninstall_pending_path('webrtc', self._install_dir.parent).exists()
        self._setup_ui()

    # --- public API -----------------------------------------------------------------

    def update_settings(self, webrtc_settings: WebRTCSettings) -> None:
        self._settings = webrtc_settings
        self._web_port.setValue(webrtc_settings.web_port)
        self._host_ip.setText(webrtc_settings.host_ip)
        self._hostname.setText(webrtc_settings.hostname)
        self._update_firewall_button()

    def get_settings(self) -> WebRTCSettings:
        return WebRTCSettings(
            web_port=self._web_port.value(),
            host_ip=self._host_ip.text().strip(),
            hostname=normalize_hostname(self._hostname.text()),
        )

    def set_server_running(self, running: bool, url: str | None = None) -> None:
        """Update buttons/URL to reflect the current server state."""
        self._start_server_btn.setEnabled(not running)
        self._stop_server_btn.setEnabled(running)
        self._web_port.setEnabled(not running)
        self._host_ip.setEnabled(not running)
        self._hostname.setEnabled(not running)
        self._url = url if running else None
        if running:
            self._set_status_label('Running', '#2ecc71')
        else:
            self._set_status_label('Stopped', '#e74c3c')
        self._update_url_row()

    def set_server_status(self, status: str) -> None:
        """Update the status label from WebRTCServerController.status_changed."""
        lower = status.lower()
        if 'running' in lower:
            color = '#2ecc71'
        elif 'error' in lower or 'stopped' in lower:
            color = '#e74c3c'
        else:
            color = '#f39c12'
        self._set_status_label(status, color)

    def is_installed(self) -> bool:
        return find_mediamtx_binary(self._install_dir) is not None

    # --- UI -----------------------------------------------------------------------

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)

        server_group = QGroupBox('WebRTC Server')
        server_layout = QVBoxLayout(server_group)

        install_row = QHBoxLayout()
        self._install_btn = QPushButton()
        self._install_btn.setToolTip('Download and install the MediaMTX WebRTC server locally.')
        self._install_btn.setStatusTip('Downloads MediaMTX (lightweight, low-latency media server) from GitHub.')
        self._firewall_btn = QPushButton()
        self._firewall_btn.setToolTip('Add Windows Firewall rules so other devices can reach the server.')
        self._firewall_btn.setStatusTip(
            'Opens a Windows administrator prompt (UAC) to add inbound rules for the web UI and WebRTC ports.'
        )
        self._firewall_btn.setVisible(sys.platform == 'win32')
        install_row.addWidget(self._install_btn)
        install_row.addWidget(self._firewall_btn)
        install_row.addStretch()
        server_layout.addLayout(install_row)

        control_row = QHBoxLayout()
        self._start_server_btn = QPushButton('Start Server')
        self._start_server_btn.setToolTip('Manually start the local WebRTC server and web UI.')
        self._stop_server_btn = QPushButton('Stop Server')
        self._stop_server_btn.setToolTip('Stop the local WebRTC server and web UI.')
        self._stop_server_btn.setEnabled(False)
        self._server_status_label = QLabel()
        self._server_status_label.setObjectName('serverStatusLabel')
        self._server_status_label.setTextFormat(Qt.TextFormat.RichText)
        self._server_status_label.setStyleSheet('font-size: 13px; padding: 0 8px;')
        self._set_status_label('Stopped', '#e74c3c')
        control_row.addWidget(self._start_server_btn)
        control_row.addWidget(self._stop_server_btn)
        control_row.addWidget(self._server_status_label)
        control_row.addStretch()
        server_layout.addLayout(control_row)

        url_row = QHBoxLayout()
        self._url_label = QLabel()
        self._url_label.setTextFormat(Qt.TextFormat.RichText)
        self._url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._url_label.setOpenExternalLinks(True)
        self._url_label.setToolTip('Open this address in a browser on any device in the same network.')
        self._copy_url_btn = QPushButton('Copy URL')
        self._copy_url_btn.setToolTip('Copy the web UI address to the clipboard.')
        self._qr_btn = QPushButton('Show QR Code')
        self._qr_btn.setToolTip('Show a QR code for the web UI address (can be saved as PNG/SVG).')
        url_row.addWidget(self._url_label)
        url_row.addWidget(self._copy_url_btn)
        url_row.addWidget(self._qr_btn)
        url_row.addStretch()
        server_layout.addLayout(url_row)

        main_layout.addWidget(server_group)

        network_group = QGroupBox('Network Settings')
        network_layout = QFormLayout(
            network_group,
            labelAlignment=Qt.AlignmentFlag.AlignHCenter,
            formAlignment=Qt.AlignmentFlag.AlignHCenter,
            fieldGrowthPolicy=QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow,
        )
        self._web_port = QSpinBox()
        self._web_port.setRange(80, 65535)
        self._web_port.setValue(self._settings.web_port)
        self._web_port.setToolTip(
            'TCP port of the web UI that listeners open in their browser.\n'
            'Use 80 to get a short address without port number (must not be used by another program).'
        )
        self._web_port.setStatusTip('TCP port of the listener web UI.')
        network_layout.addRow('Web UI Port:', self._web_port)

        self._host_ip = QLineEdit(self._settings.host_ip)
        self._host_ip.setPlaceholderText(f'Auto-detect ({get_local_ip()})')
        self._host_ip.setToolTip(
            'Optional: IP address announced to listeners. Only needed if the machine has several network adapters.'
        )
        self._host_ip.setStatusTip('Leave empty to auto-detect the LAN IP address.')
        network_layout.addRow('Host IP (optional):', self._host_ip)

        self._hostname = QLineEdit(self._settings.hostname)
        self._hostname.setPlaceholderText('e.g. translation.lan')
        self._hostname.setToolTip(
            'Optional: DNS name shown in the URL and QR code instead of the IP address.\n'
            'Create a matching local DNS record on your router '
            "that points to this machine's IP address."
        )
        self._hostname.setStatusTip('Leave empty to show the IP address in the URL.')
        network_layout.addRow('Hostname (optional):', self._hostname)

        main_layout.addWidget(network_group)
        main_layout.addStretch()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self._install_btn.clicked.connect(self._on_install_clicked)
        self._firewall_btn.clicked.connect(self._on_firewall_clicked)
        self._start_server_btn.clicked.connect(self.start_server_requested.emit)
        self._stop_server_btn.clicked.connect(self.stop_server_requested.emit)
        self._copy_url_btn.clicked.connect(self._on_copy_url)
        self._qr_btn.clicked.connect(self._on_show_qr)
        self._web_port.editingFinished.connect(self._update_firewall_button)

        self._firewall_check_generation = 0
        self._update_install_button()
        self._update_firewall_button()
        self._update_url_row()

    def _set_status_label(self, status: str, color: str):
        self._server_status_label.setText(
            f'Server Status: <span style="font-weight: bold; color: {color};">{status}</span>'
        )

    def _update_url_row(self):
        visible = self._url is not None
        self._url_label.setVisible(visible)
        self._copy_url_btn.setVisible(visible)
        self._qr_btn.setVisible(visible)
        if self._url:
            self._url_label.setText(f'Web UI: <a href="{self._url}">{self._url}</a>')

    def _update_install_button(self):
        installed = self.is_installed()
        if installed or self._cleanup_pending:
            self._install_btn.setText('Uninstall WebRTC Server')
            self._install_btn.setToolTip('Remove the WebRTC server, its local data and settings.')
            self._install_btn.setStatusTip('Permanently removes MediaMTX and its configuration.')
            self._install_btn.setEnabled(self._uninstall_allowed and not self.installing)
        else:
            self._install_btn.setText('Install WebRTC Server')
            self._install_btn.setToolTip('Download and install the MediaMTX WebRTC server locally.')
            self._install_btn.setStatusTip('Downloads MediaMTX from GitHub Releases.')
            self._install_btn.setEnabled(not self.installing)
        self._start_server_btn.setVisible(installed)
        self._stop_server_btn.setVisible(installed)
        self._server_status_label.setVisible(installed)

    def set_uninstall_allowed(self, allowed: bool) -> None:
        self._uninstall_allowed = allowed
        if not self.installing:
            self._update_install_button()

    def finish_uninstall(self, cleanup_pending: bool) -> None:
        self._cleanup_pending = cleanup_pending
        self._update_install_button()

    def _update_firewall_button(self):
        if sys.platform != 'win32':
            return
        self._firewall_check_generation += 1
        generation = self._firewall_check_generation
        port = self._web_port.value()
        rules = webrtc_firewall_rules(port)
        self._firewall_btn.setEnabled(False)
        self._firewall_btn.setText('Checking…')
        self._firewall_check_worker = FirewallCheckWorker(port, rules=rules)
        self._firewall_check_thread = run_in_thread(
            self,
            self._firewall_check_worker,
            self._firewall_check_worker.run,
            self._firewall_check_worker.finished,
            lambda exists, gen=generation: self._on_firewall_check_finished(exists, gen),
        )

    def _on_firewall_check_finished(self, exists: bool, generation: int):
        if generation != self._firewall_check_generation:
            return
        if exists:
            self._firewall_btn.setText('Firewall rules added ✓')
            self._firewall_btn.setEnabled(False)
        else:
            self._firewall_btn.setText('Add Firewall Rules')
            self._firewall_btn.setEnabled(True)

    # --- slots ----------------------------------------------------------------------

    def _on_install_clicked(self):
        if self.is_installed() or self._cleanup_pending:
            self.uninstall_requested.emit()
            return
        if self.installing:
            return
        self.installing = True
        self.installation_changed.emit()
        self._install_btn.setEnabled(False)
        self._install_btn.setText('Downloading… 0%')
        self._installer = MediaMTXInstaller(self._install_dir)
        self._installer.progress.connect(lambda pct: self._install_btn.setText(f'Downloading… {pct}%'))
        self._install_thread = run_in_thread(
            self, self._installer, self._installer.run, self._installer.finished, self._on_install_finished
        )
        self._install_thread.finished.connect(self._on_install_thread_finished)

    def _on_install_thread_finished(self):
        self.installing = False
        self._update_install_button()
        self.installation_changed.emit()

    def _on_install_finished(self, success: bool, error_msg: str):
        if not success:
            QMessageBox.critical(self, 'Install Failed', f'Could not install the WebRTC server:\n\n{error_msg}')

    def _on_firewall_clicked(self):
        self._firewall_btn.setEnabled(False)
        self._firewall_btn.setText('Adding…')
        port = self._web_port.value()
        self._firewall_worker = FirewallRuleWorker(port, rules=webrtc_firewall_rules(port))
        self._firewall_thread = run_in_thread(
            self,
            self._firewall_worker,
            self._firewall_worker.run,
            self._firewall_worker.finished,
            self._on_firewall_finished,
        )

    def _on_firewall_finished(self, success: bool, error_msg: str):
        self._update_firewall_button()
        if not success:
            QMessageBox.critical(
                self, 'Firewall Rule Failed', f'Could not add the Windows Firewall rules:\n\n{error_msg}'
            )

    def _on_copy_url(self):
        if self._url:
            QGuiApplication.clipboard().setText(self._url)

    def _on_show_qr(self):
        if self._url:
            QrCodeDialog(self._url, self).exec()
