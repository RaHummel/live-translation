from dataclasses import dataclass, field, replace
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.model.config_models import SegmentationSettings, UserConfig
from constants import (
    CHUNK_LEN,
    CHUNK_LEN_RANGE,
    INPUT_SAMPLE_RATE,
    INPUT_SAMPLE_RATE_RANGE,
    MAX_BACKLOG_S_RANGE,
    MAX_SEGMENT_WORDS_RANGE,
    MAX_SPEAKING_RATE_RANGE,
    MIN_SEGMENT_WORDS_RANGE,
    OUTPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE_RANGE,
    SEGMENT_WORDS_MIN_GAP,
)


@dataclass
class AdvancedSettings:
    """Expert settings that are hidden from the main window and edited in :class:`AdvancedSettingsDialog`."""

    input_sample_rate: int | None = None
    output_sample_rate: int | None = None
    chunk_len: int = CHUNK_LEN
    segmentation: SegmentationSettings = field(default_factory=SegmentationSettings)
    include_source_audio: bool = True

    @classmethod
    def from_config(cls, config: UserConfig) -> 'AdvancedSettings':
        return cls(
            input_sample_rate=config.input_settings.input_sample_rate,
            output_sample_rate=config.output_settings.output_sample_rate,
            chunk_len=config.output_settings.chunk_len,
            segmentation=replace(config.translator_settings.segmentation),
            include_source_audio=config.output_settings.include_source_audio,
        )


class AdvancedSettingsDialog(QDialog):
    """Dialog for audio and segmentation settings most users never need to change."""

    def __init__(self, settings: AdvancedSettings, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle('Advanced Settings')
        self.setMinimumWidth(460)
        self._setup_ui()
        self.set_settings(settings)

    def get_settings(self) -> AdvancedSettings:
        return AdvancedSettings(
            input_sample_rate=self._get_rate(self.input_rate_mode, self.input_sample_rate),
            output_sample_rate=self._get_rate(self.output_rate_mode, self.output_sample_rate),
            chunk_len=self.chunk_len.value(),
            include_source_audio=self.include_source_audio.isChecked(),
            segmentation=SegmentationSettings(
                use_interim_segmentation=self.use_interim_segmentation.isChecked(),
                min_segment_words=self.min_segment_words.value(),
                max_segment_words=self.max_segment_words.value(),
                max_speaking_rate=self.max_speaking_rate.value(),
                max_backlog_s=self.max_backlog_s.value(),
            ),
        )

    def set_settings(self, settings: AdvancedSettings) -> None:
        self._set_rate(self.input_rate_mode, self.input_sample_rate, settings.input_sample_rate, INPUT_SAMPLE_RATE)
        self._set_rate(self.output_rate_mode, self.output_sample_rate, settings.output_sample_rate, OUTPUT_SAMPLE_RATE)
        self.chunk_len.setValue(settings.chunk_len)
        self.include_source_audio.setChecked(settings.include_source_audio)

        segmentation = settings.segmentation
        self.use_interim_segmentation.setChecked(segmentation.use_interim_segmentation)
        self.min_segment_words.setValue(segmentation.min_segment_words)
        self.max_segment_words.setValue(segmentation.max_segment_words)
        self.max_speaking_rate.setValue(segmentation.max_speaking_rate)
        self.max_backlog_s.setValue(segmentation.max_backlog_s)
        self._update_segment_fields_enabled()

    def restore_defaults(self) -> None:
        self.set_settings(AdvancedSettings())

    def _setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.addWidget(self._build_audio_group())
        main_layout.addWidget(self._build_segmentation_group())

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        restore_button = self.button_box.button(QDialogButtonBox.StandardButton.RestoreDefaults)
        restore_button.clicked.connect(self.restore_defaults)
        main_layout.addWidget(self.button_box)

    @staticmethod
    def _form_layout(group: QGroupBox) -> QFormLayout:
        return QFormLayout(
            group,
            labelAlignment=Qt.AlignmentFlag.AlignLeft,
            fieldGrowthPolicy=QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow,
        )

    def _build_audio_group(self) -> QGroupBox:
        group = QGroupBox('Audio')
        layout = self._form_layout(group)

        self.input_rate_mode, self.input_sample_rate, input_row = self._rate_row(
            INPUT_SAMPLE_RATE_RANGE,
            'Automatic uses the device default if compatible, otherwise a supported fallback rate. '
            'Original audio requires 16000 Hz (Mumble) or an Opus rate (WebRTC). '
            'The effective rate is shown at startup. '
            'Manual lists every audio API entry (MME, DirectSound, WASAPI) of an input device on Windows.',
        )
        layout.addRow('Input Sample Rate (Hz):', input_row)

        self.output_rate_mode, self.output_sample_rate, output_row = self._rate_row(
            OUTPUT_SAMPLE_RATE_RANGE,
            'Sample rate of the synthesized speech. Automatic picks a rate supported by provider and output '
            '(WebRTC: Google 24000 Hz, AWS 16000 Hz; Mumble: 16000 Hz; speakers: device default if compatible). '
            'AWS Polly only supports 8000 and 16000 Hz. '
            'Manual lists every audio API entry of a speaker device on Windows.',
        )
        layout.addRow('TTS Output Sample Rate (Hz):', output_row)

        self.chunk_len = QSpinBox(minimum=CHUNK_LEN_RANGE[0], maximum=CHUNK_LEN_RANGE[1], singleStep=16)
        self.chunk_len.setToolTip(
            'Audio output buffer size in frames. Smaller values reduce latency but increase processing overhead.'
        )
        layout.addRow('Audio Buffer Length (frames):', self.chunk_len)
        self.include_source_audio = QCheckBox('Include original microphone audio')
        self.include_source_audio.setToolTip(
            'Adds an audio-only channel for embedded Mumble and WebRTC. With no target languages selected, '
            'only the microphone is streamed without a cloud service. Requires mono input; '
            'Mumble uses the bundled library sample rate (default 16000 Hz). '
            'Inactive for speaker output and custom Mumble servers.'
        )
        layout.addRow(self.include_source_audio)
        return group

    @staticmethod
    def _rate_row(rate_range: tuple[int, int], tooltip: str) -> tuple[QComboBox, QSpinBox, QHBoxLayout]:
        """Automatic/Manual selector with a spin box that is only enabled for manual rates."""
        mode = QComboBox()
        mode.addItem('Automatic', 'auto')
        mode.addItem('Manual', 'manual')
        mode.setToolTip(tooltip)
        rate = QSpinBox(minimum=rate_range[0], maximum=rate_range[1], singleStep=1000)
        rate.setToolTip('Used exactly as entered; startup fails if it is not supported. No resampling is performed.')
        mode.currentIndexChanged.connect(lambda _index: rate.setEnabled(mode.currentData() == 'manual'))
        row = QHBoxLayout()
        row.addWidget(mode)
        row.addWidget(rate)
        return mode, rate, row

    @staticmethod
    def _set_rate(mode: QComboBox, rate: QSpinBox, value: int | None, default: int) -> None:
        mode.setCurrentIndex(0 if value is None else 1)
        rate.setEnabled(value is not None)
        rate.setValue(value or default)

    @staticmethod
    def _get_rate(mode: QComboBox, rate: QSpinBox) -> int | None:
        return None if mode.currentData() == 'auto' else rate.value()

    def _build_segmentation_group(self) -> QGroupBox:
        group = QGroupBox('Segmentation')
        layout = self._form_layout(group)

        self.use_interim_segmentation = QCheckBox('Translate before the speaker pauses')
        self.use_interim_segmentation.setToolTip(
            'Cuts interim transcripts into segments at punctuation or the word limit, so fast speakers are '
            'translated without waiting for the end of the utterance.'
        )
        self.use_interim_segmentation.toggled.connect(self._update_segment_fields_enabled)
        layout.addRow(self.use_interim_segmentation)

        self.min_segment_words = QSpinBox(minimum=MIN_SEGMENT_WORDS_RANGE[0], maximum=MIN_SEGMENT_WORDS_RANGE[1])
        self.min_segment_words.setToolTip('A segment is only sent at a punctuation mark once it has this many words.')
        self.min_segment_words.valueChanged.connect(self._sync_max_segment_minimum)
        layout.addRow('Min. Words per Segment:', self.min_segment_words)

        self.max_segment_words = QSpinBox(minimum=MAX_SEGMENT_WORDS_RANGE[0], maximum=MAX_SEGMENT_WORDS_RANGE[1])
        self.max_segment_words.setToolTip(
            'A segment is cut at the latest after this many words, even without a punctuation mark.'
        )
        layout.addRow('Max. Words per Segment:', self.max_segment_words)

        self.max_speaking_rate = QDoubleSpinBox(
            minimum=MAX_SPEAKING_RATE_RANGE[0], maximum=MAX_SPEAKING_RATE_RANGE[1], singleStep=0.05, decimals=2
        )
        self.max_speaking_rate.setToolTip(
            'Upper limit for the speech speed-up used to catch up with a growing backlog. 1.0 disables it.'
        )
        layout.addRow('Max. Speaking Rate:', self.max_speaking_rate)

        self.max_backlog_s = QDoubleSpinBox(
            minimum=MAX_BACKLOG_S_RANGE[0], maximum=MAX_BACKLOG_S_RANGE[1], singleStep=0.5, decimals=1, suffix=' s'
        )
        self.max_backlog_s.setToolTip('Backlog at which the maximum speaking rate is reached.')
        layout.addRow('Backlog for Max. Rate:', self.max_backlog_s)
        return group

    def _sync_max_segment_minimum(self, min_words: int) -> None:
        self.max_segment_words.setMinimum(max(MAX_SEGMENT_WORDS_RANGE[0], min_words + SEGMENT_WORDS_MIN_GAP))

    def _update_segment_fields_enabled(self) -> None:
        enabled = self.use_interim_segmentation.isChecked()
        self.min_segment_words.setEnabled(enabled)
        self.max_segment_words.setEnabled(enabled)
