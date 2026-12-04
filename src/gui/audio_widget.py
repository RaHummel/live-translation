import logging
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QGroupBox, QStackedWidget, QVBoxLayout, QWidget

from config.model.config_models import InputSettings, OutputSettings
from constants import OUTPUT, OutputMethod
from gui.device_combo import select_device_in_combo
from gui.mumble_widget import MumbleWidget
from gui.speaker_widget import SpeakerWidget
from gui.webrtc_widget import WebRTCWidget
from inputs.microphone import Microphone

LOGGER = logging.getLogger(__name__)


class AudioWidget(QWidget):
    """Audio tab: input device on top, output method with settings below."""

    def __init__(
        self,
        input_settings: InputSettings,
        output_settings: OutputSettings,
        automatic_sample_rates: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self._input_settings = input_settings
        self._output_settings = output_settings
        self._automatic_sample_rates = automatic_sample_rates
        self._setup_ui()

    def update_settings(
        self,
        input_settings: InputSettings,
        output_settings: OutputSettings,
        automatic_sample_rates: bool | None = None,
    ) -> None:
        if automatic_sample_rates is not None:
            self._automatic_sample_rates = automatic_sample_rates
        self._refresh_input_devices(input_settings.input_device_index, input_settings.input_device)
        self._input_settings = input_settings

        if output_settings.output_method:
            self.output_method.setCurrentText(output_settings.output_method)
        self.mumble_widget.update_settings(output_settings.mumble_settings)
        self.webrtc_widget.update_settings(output_settings.webrtc_settings)
        self.speaker_widget.update_settings(output_settings.speaker_settings)
        self._output_settings = output_settings

    def set_automatic_sample_rates(self, enabled: bool) -> None:
        if self._automatic_sample_rates == enabled:
            return
        selected_index = self.input_device.currentData()
        selected_name = self.input_device.currentText()
        self._automatic_sample_rates = enabled
        self._refresh_input_devices(selected_index, selected_name)

    def _refresh_input_devices(self, selected_index: int | None, selected_name: str | None) -> None:
        self.input_device.clear()
        devices = Microphone.list_input_devices(group_host_apis=self._automatic_sample_rates)
        for device in devices:
            device_name = device['name']
            if not self._automatic_sample_rates and sys.platform == 'win32' and device.get('host_api_name') is not None:
                device_name += f' ({device["host_api_name"]})'
            self.input_device.addItem(device_name, device['index'])
        select_device_in_combo(self.input_device, selected_index, selected_name)

    def get_input_settings(self, input_sample_rate: int, input_channels: int) -> InputSettings:
        """Collects the input settings; sample rate and channels come from the advanced settings."""
        return InputSettings(
            input_device=self.input_device.currentText(),
            input_device_index=self.input_device.currentData(),
            input_channels=input_channels,
            input_sample_rate=input_sample_rate,
        )

    def get_output_settings(
        self,
        output_sample_rate: int,
        chunk_len: int,
        mumble_superuser_password: str | None,
        include_source_audio: bool,
    ) -> OutputSettings:
        """Collects output settings, with audio options supplied by the advanced settings."""
        return OutputSettings(
            output_method=self.output_method.currentText(),
            output_sample_rate=output_sample_rate,
            chunk_len=chunk_len,
            speaker_settings=self.speaker_widget.get_settings(),
            mumble_settings=self.mumble_widget.get_settings(mumble_superuser_password),
            webrtc_settings=self.webrtc_widget.get_settings(),
            include_source_audio=include_source_audio,
        )

    @staticmethod
    def _form_layout(group: QGroupBox) -> QFormLayout:
        return QFormLayout(
            group,
            labelAlignment=Qt.AlignmentFlag.AlignHCenter,
            formAlignment=Qt.AlignmentFlag.AlignHCenter,
            fieldGrowthPolicy=QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow,
        )

    def _setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.addWidget(self._build_input_group())
        main_layout.addWidget(self._build_output_group())

        self.output_stacked = QStackedWidget()
        self.speaker_widget = SpeakerWidget(self._output_settings.speaker_settings)
        self.mumble_widget = MumbleWidget(self._output_settings.mumble_settings)
        self.webrtc_widget = WebRTCWidget(self._output_settings.webrtc_settings)
        self._output_widget_map = {
            OutputMethod.SPEAKER: self.speaker_widget,
            OutputMethod.MUMBLE: self.mumble_widget,
            OutputMethod.WEBRTC: self.webrtc_widget,
        }
        self.output_stacked.addWidget(self.speaker_widget)
        self.output_stacked.addWidget(self.mumble_widget)
        self.output_stacked.addWidget(self.webrtc_widget)

        if self._output_settings.output_method:
            self.output_method.setCurrentText(self._output_settings.output_method)
        self._update_output_fields(self.output_method.currentText())

        main_layout.addWidget(self.output_stacked, 0)
        main_layout.addStretch()

    def _build_input_group(self) -> QGroupBox:
        group = QGroupBox('Input')
        layout = self._form_layout(group)

        self.input_device = QComboBox()
        self._refresh_input_devices(
            self._input_settings.input_device_index,
            self._input_settings.input_device,
        )
        tip_text = (
            'Select the microphone. Windows host API duplicates are combined; automatic mode uses the '
            'compatible host API with the lowest latency reported by PortAudio. Disable automatic sample rates '
            'in Advanced Settings to select a Windows host API explicitly.'
        )
        self.input_device.setStatusTip(tip_text)
        self.input_device.setToolTip(tip_text)
        layout.addRow('Input Device:', self.input_device)
        return group

    def _build_output_group(self) -> QGroupBox:
        group = QGroupBox('Output')
        layout = self._form_layout(group)

        self.output_method = QComboBox()
        self.output_method.addItems(OUTPUT)
        self.output_method.setToolTip('Choose how the translated audio will be output.')
        self.output_method.setStatusTip('Select the output method for translated audio.')
        self.output_method.currentTextChanged.connect(self._update_output_fields)
        layout.addRow('Output Method:', self.output_method)
        return group

    def _update_output_fields(self, text: str) -> None:
        if not hasattr(self, 'output_stacked'):
            return
        widget = self._output_widget_map.get(text)
        if widget:
            self.output_stacked.setCurrentWidget(widget)
        else:
            LOGGER.error(f'Unknown output method selected: {text}. Defaulting to speaker widget.')
            self.output_stacked.setCurrentWidget(self.speaker_widget)

    def set_source_settings_locked(self, locked: bool) -> None:
        self.input_device.setEnabled(not locked)
        self.mumble_widget.setEnabled(not locked)
        self.webrtc_widget.setEnabled(not locked)

    def source_audio_available(self) -> bool:
        method = self.output_method.currentText()
        return method == OutputMethod.WEBRTC or (
            method == OutputMethod.MUMBLE and not self.mumble_widget.use_custom_server
        )
