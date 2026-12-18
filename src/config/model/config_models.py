from dataclasses import dataclass, field
from typing import Dict, Optional

from constants import WEB_UI_DEFAULT_PORT, Provider


@dataclass
class InputSettings:
    input_device: Optional[str]
    input_device_index: Optional[int]
    input_sample_rate: int | None
    input_channels: int

    def require_sample_rate(self) -> int:
        """Return the concrete runtime rate, never the persisted Auto sentinel."""
        if self.input_sample_rate is None:
            raise ValueError('Automatic input sample rate must be resolved before creating audio components.')
        return self.input_sample_rate


@dataclass
class SpeakerSettings:
    output_device: Optional[str]
    output_device_index: Optional[int]
    language_channel_mapping: Dict[str, int] = field(default_factory=dict)


@dataclass
class MumbleSettings:
    ip_address: str
    port: int
    language_channel_mapping: Dict[str, str]
    use_custom_server: bool = False
    superuser_password: Optional[str] = None


@dataclass
class WebRTCSettings:
    web_port: int = WEB_UI_DEFAULT_PORT
    # Optional override for the LAN IP announced to clients (empty = auto-detect).
    host_ip: str = ''
    # Optional DNS name shown in the web UI URL / QR code instead of the IP (e.g. 'translation.lan').
    hostname: str = ''


@dataclass
class OutputSettings:
    output_method: Optional[str]
    output_sample_rate: int | None
    chunk_len: int
    speaker_settings: SpeakerSettings
    mumble_settings: MumbleSettings
    webrtc_settings: WebRTCSettings = field(default_factory=WebRTCSettings)
    include_source_audio: bool = True

    def require_sample_rate(self) -> int:
        """Return the concrete runtime TTS rate, never the persisted Auto sentinel."""
        if self.output_sample_rate is None:
            raise ValueError('Automatic output sample rate must be resolved before creating audio components.')
        return self.output_sample_rate


@dataclass
class LanguageSettings:
    voice_id: str
    show_transcript: bool
    engine: str = 'standard'


@dataclass
class AWSSettings:
    region: str
    source_language: str
    show_source_transcript: bool
    target_languages: Dict[str, LanguageSettings]


@dataclass
class SegmentationSettings:
    use_interim_segmentation: bool = True
    min_segment_words: int = 3
    max_segment_words: int = 30
    max_speaking_rate: float = 1.4
    max_backlog_s: float = 6.0


@dataclass
class GoogleSettings:
    credentials_path: str
    source_language: str
    show_source_transcript: bool
    target_languages: Dict[str, LanguageSettings]
    endpointing_sensitivity: str = 'short'
    region: str = 'eu'


@dataclass
class TranslatorSettings:
    translator: str
    aws_settings: Optional[AWSSettings] = field(default=None)
    google_settings: Optional[GoogleSettings] = field(default=None)
    segmentation: SegmentationSettings = field(default_factory=SegmentationSettings)

    def provider_settings(self) -> AWSSettings | GoogleSettings | None:
        """Settings of the selected translator provider (None if not configured / unknown provider)."""
        if self.translator == Provider.AWS:
            return self.aws_settings
        if self.translator == Provider.GOOGLE:
            return self.google_settings
        return None


@dataclass
class UserConfig:
    input_settings: InputSettings
    output_settings: OutputSettings
    translator_settings: TranslatorSettings
    theme: str = 'light'
